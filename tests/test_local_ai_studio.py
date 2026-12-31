# -*- coding: utf-8 -*-
"""本地大模型创作中心 (GGUF + llama.cpp + stable-diffusion.cpp) 端到端测试套件。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import subprocess
import sys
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

    def get_models_dir(self) -> Path:
        return self.data_dir / "models"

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


def test_extension_store_nested_targz_install_and_pre_modify_hook(tmp_path: Path, monkeypatch) -> None:
    cfg = _TempConfig(tmp_path)
    store = ExtensionStore(cfg)

    # 构造模拟嵌套目录 + 相对软链的官方 tar.gz 包
    buf = io.BytesIO()
    exe_name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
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

    if sys.platform == "win32":
        # Windows 无法直接运行 tar 中的 sh 脚本，检查实际解压出的内容。
        def probe_version(path, key):
            assert key == "llama_cpp" and Path(path).read_bytes() == script_bytes
            return "version: 13024 (abc1234)"

        monkeypatch.setattr(store, "_version", probe_version)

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
            # 先读完请求，避免 Windows 在关闭连接时重置尚未读完的 TCP 流。
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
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
            else:
                self.send_error(404)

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
        from services.local_ai_api_server import LocalAiApiServer
        api_srv = LocalAiApiServer.instance(cfg)
        assert api_srv.is_running is True
        assert bound_url == api_srv.base_url
        assert cfg.get_config_value("ai_translate_base_url") == bound_url
        assert cfg.get_config_value("video_subtitle_ai_fix_base_url") == bound_url
        assert cfg.get_config_value("video_subtitle_use_ai_fix") is True
    finally:
        try:
            from services.local_ai_api_server import LocalAiApiServer
            LocalAiApiServer.instance(cfg).stop()
        except Exception:
            pass
        eng.shutdown_all()
        srv.shutdown()
        srv.server_close()


def test_context_auto_expands_and_fixed_mode_trims_whole_turns(tmp_path: Path) -> None:
    import httpx
    from services._local_ai_engine.context_window import (
        AUTO_CONTEXT, initial_context, history_for_chat, memory_context_limit,
    )

    native = 1_048_576
    messages = [{"role": "system", "content": "system"}]
    for i in range(19):
        messages.extend([{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}"}])
    messages.append({"role": "user", "content": "now"})
    assert len(history_for_chat(messages[1:], native)) == 39
    assert initial_context(3072, 4096) == 3072
    assert initial_context(native, 32768) == 65536
    assert initial_context(native, 4096, minimum=131073) == 262144
    assert initial_context(native, 4096, minimum=2_000_000) == native

    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService(cfg)
    assert eng.get_launch_params()["ctx_size"] == AUTO_CONTEXT
    rec = {"id": "test", "title": "Test", "capability": "chat", "llama_context_size": 8192,
           "llama_adaptive_context": True, "llama_allocated_context": 8192, "llama_native_context": native}
    eng._loaded_model = rec
    sent = []
    def backend(req):
        payload = json.loads(req.content)
        if req.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"input_tokens": len(payload["messages"]) * 500})
        sent.append(payload)
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

    def expand(record, *, minimum_context, **kwargs):
        assert not eng._active_generations
        assert minimum_context == 24096
        eng._loaded_model = dict(record, llama_context_size=32768, llama_allocated_context=32768)

    real = httpx.Client
    with (
        patch.object(type(eng), "api_base_url", "http://localhost/v1"),
        patch.object(type(eng), "is_llama_running", True),
        patch("services.local_ai_engine_service.httpx.Client", side_effect=lambda **kw: real(transport=httpx.MockTransport(backend))),
        patch.object(eng, "load_model", side_effect=expand) as load,
    ):
        response = eng.stream_chat_completion(messages)
        assert response["answer"] == "done" and len(sent) == 1
        assert sent[0]["messages"] == messages and load.call_count == 1
        eng._loaded_model = dict(rec, llama_adaptive_context=False)
        eng.stream_chat_completion(messages)
        assert load.call_count == 1
        assert sent[1]["messages"] == [messages[0], *messages[-7:]]
        assert sent[1]["messages"][1]["role"] == "user" and sent[1]["messages"][-1]["content"] == "now"
        assert len(messages) == 40

    # 估算工具只读模型布局，内存紧张时避免强行分配超长 KV。
    import subprocess
    executable = tmp_path / "llama-server.exe"
    (tmp_path / "llama-fit-params.exe").touch()
    with (
        patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="Vulkan0 7000 40000 700\nHost 3000 0 100\n")),
        patch("services.gguf_model_service.detect_hardware_budget", return_value={"avail_ram_gb": 20, "free_vram_gb": 10}),
    ):
        limit = memory_context_limit(executable, tmp_path / "demo.gguf", native, gpu_id=0, use_gpu=True,
                                     kv="q8_0", parallel=1, flash=True, ple="", projector="")
        assert 65536 < limit < native


def test_context_selector_persists_global_and_single_model_settings(tmp_path: Path) -> None:
    cfg = _TempConfig(tmp_path)
    page = _fake_page()
    model = tmp_path / "model.gguf"
    model.write_bytes(_build_synthetic_gguf_bytes(
        [("general.architecture", "llama"), ("llama.context_length", 1048576)], []
    ))
    rec = GgufModelService.instance(cfg).import_local_gguf(model, capability="chat")
    view = LocalAiView(page, cfg)
    assert view.param_ctx_dropdown.value == "-1" and "1M" in view._context_label.value
    view.param_ctx_dropdown.value = "0"
    view._on_save_launch_params()
    assert view.engine_service.get_launch_params()["ctx_size"] == 0
    view._on_context_settings()
    dialog = page.show_dialog.call_args.args[0]
    dropdown, custom, _ = dialog.content.content.controls[1].controls
    assert {"", "-1", "0", "1048576", "custom"} <= {o.key for o in dropdown.options}
    dropdown.value = "custom"
    custom.value = "192k"
    dialog.actions[0].controls[-1].controls[-1].on_click(None)
    assert view.engine_service.get_launch_params(rec["id"])["ctx_size"] == 196608
    assert view.engine_service.get_launch_params()["ctx_size"] == 0
    assert "192K" in view._context_label.value


def test_chat_budget_and_reasoning_only_retry(tmp_path: Path) -> None:
    import httpx
    from services._local_ai_engine.llama_runtime_mixin import _apply_chat_budget

    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService(cfg)
    eng._loaded_model = {"id": "demo", "capability": "chat", "llama_context_size": 8192}
    calls = []
    results = [
        ({"reasoning_content": "只有思考"}, "length"),
        ({"content": "正式回复"}, "stop"),
        ({"content": "部分正文"}, "length"),
        ({"reasoning_content": "准备调用", "tool_calls": [{"index": 0, "function": {"name": "demo"}}]}, "tool_calls"),
    ]

    def handle(request):
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"input_tokens": 611})
        calls.append(json.loads(request.content))
        delta, reason = results.pop(0)
        events = [{"choices": [{"delta": delta}]}, {"choices": [{"delta": {}, "finish_reason": reason}]}]
        return httpx.Response(200, text="".join(f"data: {json.dumps(ev)}\n\n" for ev in events) + "data: [DONE]\n\n")

    transport = httpx.MockTransport(handle)
    real_client = httpx.Client
    with (
        patch.object(type(eng), "api_base_url", "http://localhost/v1"),
        patch("services.local_ai_engine_service.httpx.Client", side_effect=lambda **kw: real_client(transport=transport)),
    ):
        msgs = [{"role": "user", "content": "你好"}]
        result = eng.stream_chat_completion(msgs, max_tokens=32768)
        assert calls[0]["max_tokens"] == 7581 and 0 < calls[0]["reasoning_budget_tokens"] < 7581
        assert calls[1]["reasoning_budget_tokens"] == 0 and not calls[1]["chat_template_kwargs"]["enable_thinking"]
        assert result["retried_without_thinking"] and result["answer"] == "正式回复"
        assert result["finish_reason"] == "stop" and result["tokens"] == 2
        result = eng.stream_chat_completion(msgs)
        assert result["answer"] == "部分正文" and result["finish_reason"] == "length"
        result = eng.stream_chat_completion(msgs)
        assert result["tool_calls"] and not result["retried_without_thinking"] and len(calls) == 4

    with real_client(transport=transport) as client:
        payload = {"messages": msgs, "max_tokens": 32768}
        _apply_chat_budget(client, "http://localhost/v1", payload, 65536, limit_thinking=True)
        assert payload["max_tokens"] == 32768
        with pytest.raises(ValueError, match="上下文"):
            _apply_chat_budget(client, "http://localhost/v1", payload, 512, limit_thinking=True)


def test_tiny_image_and_retry_from_saved_conversation(tmp_path: Path) -> None:
    import base64
    from PIL import Image
    from services.local_ai_engine_service import encode_image_for_vlm

    cfg = _TempConfig(tmp_path)
    model = tmp_path / "vision.gguf"
    model.write_bytes(b"GGUF")
    rec = GgufModelService.instance(cfg).import_local_gguf(model, capability="vision")
    img = tmp_path / "icon.png"
    Image.new("RGB", (55, 64), "red").save(img)
    uri = encode_image_for_vlm(img)
    with Image.open(io.BytesIO(base64.b64decode(uri.split(",")[1]))) as decoded:
        assert decoded.size == (330, 384)
    with Image.open(img) as original:
        assert original.size == (55, 64)

    view = LocalAiView(_fake_page(), cfg)
    question = {"role": "user", "images": [str(img)], "content": "这是什么"}
    blank = {"role": "assistant", "thinking": "仅返回思考", "content": ""}
    session = view._current_session()
    session["messages"] = [question, blank]
    view.prompt_input.value = "还没发的草稿"
    with (
        patch.object(view, "_ensure_engine_installed_blocking"),
        patch.object(view.engine_service, "load_model"),
        patch.object(view.engine_service, "stream_chat_completion", return_value={"thinking": "", "answer": "图标"}) as stream,
    ):
        view._on_send_click(retry_msg=blank)
        for _ in range(100):
            if not view._is_generating:
                break
            time.sleep(0.02)
        assert stream.call_count == 1 and not stream.call_args.kwargs["enable_thinking"]
        assert stream.call_args.args[0][-1] == question
        assert view.prompt_input.value == "还没发的草稿"
        assert len(session["messages"]) == 2
        assert session["messages"][0] == question
        assert session["messages"][1]["content"] == "图标"


def test_engine_upgrade_required_error_on_unknown_architecture(tmp_path: Path) -> None:
    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService(cfg)
    dummy_model = tmp_path / "brand_new_qwen5.gguf"
    dummy_model.write_bytes(b"GGUF")

    fake_bin = tmp_path / "fake_llama_server.py"
    fake_bin.write_text("import sys\nsys.exit('llama_model_load: error loading model: unknown model architecture: qwen5')\n", encoding="utf-8")
    spawn = subprocess.Popen

    def run_fake(cmd, **kwargs):
        if cmd[0] == str(fake_bin):
            cmd = [sys.executable, *cmd]
        return spawn(cmd, **kwargs)

    with patch.object(eng, "_resolve_engine_binary", return_value=fake_bin), patch.object(subprocess, "Popen", side_effect=run_fake):
        with pytest.raises(EngineUpgradeRequiredError):
            eng.load_model({"id": "test:Q4", "title": "Qwen5", "capability": "chat", "model_path": str(dummy_model)})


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
            self.encoding = "utf-8"
            self.headers = {"content-type": content_type}

        def iter_bytes(self, _chunk_size: int = 8192):
            yield self.text.encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _FakeClient:
        def __init__(self, **_kw) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def stream(self, _method: str, url: str, **_kw):
            return _FakeResp(200, sample_html, "text/html; charset=utf-8")

    def _fake_get(url: str, **_kw):
        if "bing.com/search" in url:
            return _FakeResp(200, sample_rss, "application/rss+xml")
        return _FakeResp(200, sample_html, "text/html; charset=utf-8")

    with (
        patch("services.local_ai_engine_service.httpx.get", side_effect=_fake_get),
        patch("services._local_ai_engine.web_and_runtime_utils.httpx.Client", _FakeClient),
        patch("services._local_ai_engine.web_and_runtime_utils._is_public_url", return_value=True),
    ):
        sources = search_web_context("Python 3.13 新特性", max_results=4)

    assert len(sources) == 1  # Flet 与本次 Python 3.13 问题无关
    assert sources[0]["title"] == "Python 3.13 正式发布新特性一览"
    assert sources[0]["url"] == "https://example.org/python313"
    assert "Python 3.13 带来了更快解释器" in sources[0]["excerpt"]

    augmented = format_web_search_prompt("Python 3.13 有哪些新特性？", sources)
    assert "[1] 标题：Python 3.13 正式发布新特性一览" in augmented
    assert "https://example.org/python313" in augmented
    assert "Python 3.13 有哪些新特性？" in augmented


def test_web_search_recovers_topic_and_checks_release_sources(tmp_path: Path) -> None:
    import httpx
    from services._local_ai_engine.web_query import resolve_web_query, release_answer, release_target

    turns = [
        {"role": "user", "content": "去找下flet最新版本"},
        {"role": "assistant", "content": "错误答案 v5.79.0", "sources": [{"title": "去（汉语文字）"}]},
        {"role": "user", "content": "你确定你找对了吗"},
        {"role": "assistant", "content": "没找对", "sources": [{"title": "你（汉语文字）"}]},
        {"role": "user", "content": "找啊"},
    ]
    for n in (1, 3, 5):
        assert resolve_web_query(turns[:n]) == "flet 最新版本"
    assert resolve_web_query([turns[-1]]) == ""
    assert resolve_web_query([{"role": "user", "content": "私人草稿"}, turns[-1]]) == ""
    assert resolve_web_query([*turns, {"role": "user", "content": "去找下numpy最新版本"}]) == "numpy 最新版本"
    assert resolve_web_query([*turns, {"role": "user", "content": "这是什么", "images": ["private.png"]}]) == ""
    assert resolve_web_query([{"role": "user", "content": r"帮我查下 C:\work\notes.txt"}]) == ""
    assert release_target("flet-dev/flet 最新版") == "flet-dev/flet"
    assert not release_target("Flet 最新版本有哪些变化")
    assert "未能" in release_answer("flet 最新版本", [])

    def response(url, **_):
        data = {
            "https://pypi.org/pypi/flet/json": {"info": {
                "version": "2.8.3", "project_urls": {"Repository": "https://github.com/flet-dev/flet"}
            }},
            "https://api.github.com/repos/flet-dev/flet/releases/latest": {
                "tag_name": "v2.8.3", "published_at": "2026-04-01T12:00:00Z",
            },
        }
        return httpx.Response(200, json=data[url], request=httpx.Request("GET", url))

    cfg = _TempConfig(tmp_path)
    view = LocalAiView(_fake_page(), cfg)
    session = view._current_session()
    session["messages"] = list(turns)
    view._enable_web_search = True
    view._set_generating_ui(True)
    with (
        patch("services.local_ai_engine_service.httpx.get", side_effect=response) as get,
        patch.object(view.engine_service, "load_model") as load,
        patch.object(view.agent_harness, "run_turn") as agent,
        patch.object(view, "_run_on_ui", side_effect=lambda f: f()),
    ):
        view._run_chat_stream_worker(
            {"id": "fixture", "title": "Fixture", "capability": "chat"}, session, turns,
            threading.Event(), ft.Text(), ft.Container(), ft.Text(), ft.Text(), ft.ProgressBar(),
        )
    assert get.call_count == 2
    load.assert_not_called()
    agent.assert_not_called()
    reply = session["messages"][-1]
    assert reply["web_query"] == "flet 最新版本" and len(reply["sources"]) == 2
    assert "2.8.3" in reply["content"] and "5.79.0" not in reply["content"]
    assert resolve_web_query([reply, turns[-1]]) == "flet 最新版本"
    reply["sources"][1]["version"] = "2.8.4"
    conflict = release_answer(reply["web_query"], reply["sources"])
    assert "2.8.3" in conflict and "2.8.4" in conflict and "不同" in conflict


@pytest.mark.parametrize("text", [
    "这次怎么这么快", "我是说filet", "我是说 Flet", "?", "？", "？！", "...", "确认", "对", "继续",
    "你查的什么", "你搜索的结果不对", "为什么我说什么他都在联网检索", "我说的是最新版本",
    "帮我把这张图压缩到 500KB", "查找当前目录下的文件", "你能做什么", "帮我写查询实时天气的脚本",
    "别再搜了", "不用联网，告诉我 Flet 最新版本", "don't search the web for the latest release",
])
def test_web_search_does_not_treat_conversation_as_a_query(text: str) -> None:
    from services._local_ai_engine.web_query import resolve_web_query

    previous = {"role": "assistant", "web_query": "flet 最新版本", "content": "上次回答"}
    assert not resolve_web_query([previous, {"role": "user", "content": text}])


def test_web_search_requires_intent_and_respects_topic_changes() -> None:
    from services._local_ai_engine.web_query import resolve_web_query

    def user(text):
        return {"role": "user", "content": text}

    history = [user("帮我搜一下 Flet 教程"), {"role": "assistant", "web_query": "Flet 教程"}]
    assert resolve_web_query(history) == ""
    assert resolve_web_query([*history, user("再查一遍")]) == "Flet 教程"
    assert not resolve_web_query([*history, user("帮我改代码"), {"role": "assistant", "content": "好的"}, user("找啊")])
    assert resolve_web_query([*history, user("搜索一下 Python 文档")]) == "Python 文档"
    assert resolve_web_query([user("明天上海天气怎么样")]) == "明天上海天气怎么样"
    assert resolve_web_query([user("Flet最新版本")]) == "Flet 最新版本"
    assert resolve_web_query([user("please look up Flet docs")]) == "Flet docs"


def test_worker_skips_web_even_when_enabled_for_conversational_followups(tmp_path: Path) -> None:
    from views.ai._local_ai import generation_workers_mixin as worker

    cfg = _TempConfig(tmp_path)
    cfg.set_config_value("local_ai_enable_web_search", True)
    view = LocalAiView(_fake_page(), cfg)
    assert view._web_label.value == "按需联网"
    session = view._current_session()
    session["messages"] = [{"role": "assistant", "web_query": "flet 最新版本", "content": "上次回答"}]
    rec = {"id": "fixture", "title": "Fixture", "capability": "chat"}
    with (
        patch.object(view, "_ensure_engine_installed_blocking"),
        patch.object(view.engine_service, "load_model"),
        patch.object(view, "_run_on_ui", side_effect=lambda f: f()),
        patch.object(view.agent_harness, "run_turn", return_value={"answer": "本地回答", "thinking": ""}) as local,
        patch.object(worker, "search_web_context", return_value=[]) as search,
    ):
        def send(text):
            session["messages"].append({"role": "user", "content": text})
            view._set_generating_ui(True)
            view._run_chat_stream_worker(
                rec, session, list(session["messages"]), threading.Event(),
                ft.Text(), ft.Container(), ft.Text(), ft.Text(), ft.ProgressBar(),
            )
            return session["messages"][-1]

        for text in ("这次怎么这么快", "我是说filet", "?", "？"):
            reply = send(text)
            assert reply["content"] == "本地回答" and not reply["sources"] and not reply["web_query"]
            assert local.call_args.args[0][-1]["content"] == text
        search.assert_not_called()
        assert local.call_count == 4
        send("帮我搜一下 Flet 教程")
        search.assert_called_once_with("Flet 教程", max_results=5)
        view._on_toggle_web_search()
        assert view._web_label.value == "联网搜索"
        assert send("去找下flet最新版本")["content"] == "本地回答"
        assert search.call_count == 1


def test_web_search_filters_unrelated_dictionary_results():
    import httpx

    def response(url, **_):
        if "bing.com" in url:
            return httpx.Response(200, text="<rss><channel><item><title>找（汉语汉字）</title>"
                                           "<link>https://example.com/dict</link></item></channel></rss>")
        assert "wikipedia.org" in url
        return httpx.Response(200, json={"query": {"search": [{"title": "你", "snippet": "汉语字典"}]}})

    with patch("services.local_ai_engine_service.httpx.get", side_effect=response):
        assert search_web_context("Flet 更新内容") == []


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
        assert seen_calls["img"] == ("local:Z-Image", 512, 512, 8)

        r_vid = json.loads(call_handler("mtools_local_ai", action="generate_video", prompt="waves", video_frames=9))
        assert r_vid["ok"] is True
        assert seen_calls["vid"] == ("local:Wan21-Video", 480, 272, 9, 15)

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


def _build_synthetic_gguf_bytes(kv_items: list[tuple[str, Any]], tensors: list[tuple[str, tuple[int, ...]]]) -> bytes:
    import struct

    buf = bytearray(b"GGUF")
    buf.extend(struct.pack("<IQQ", 3, len(tensors), len(kv_items)))

    def _pack_str(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    for k, val in kv_items:
        buf.extend(_pack_str(k))
        if isinstance(val, bool):
            buf.extend(struct.pack("<I?", 7, val))
        elif isinstance(val, int):
            buf.extend(struct.pack("<II", 4, val))
        elif isinstance(val, str):
            buf.extend(struct.pack("<I", 8))
            buf.extend(_pack_str(val))
        elif isinstance(val, list):
            buf.extend(struct.pack("<IIQ", 9, 8, len(val)))
            for item in val:
                buf.extend(_pack_str(str(item)))

    for tname, dims in tensors:
        buf.extend(_pack_str(tname))
        buf.extend(struct.pack("<I", len(dims)))
        for d in dims:
            buf.extend(struct.pack("<Q", d))
        buf.extend(struct.pack("<IQ", 0, 0))

    return bytes(buf)


def test_dynamic_gguf_header_adaptation_seconds_video_and_scroll_size_probe(tmp_path: Path) -> None:
    from services.gguf_model_service import inspect_gguf_file
    from services.local_ai_engine_service import resolve_video_timing

    cfg = _TempConfig(tmp_path)
    gguf_svc = GgufModelService.instance(cfg)

    # 1. 完全不在预设列表中的未知音频克隆模型：通过二进制 GGUF 头识别为 tts 而非误判为 vision
    tts_dir = tmp_path / "mystery_audio_lab"
    tts_dir.mkdir()
    main_tts = tts_dir / "unknown_backbone_v9_q4_k_m.gguf"
    mm_tts = tts_dir / "mmproj-unknown-f16.gguf"
    main_tts.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "llama"), ("llama.context_length", 3072)],
            [("token_embd.weight", (1024, 32000))],
        )
    )
    mm_tts.write_bytes(
        _build_synthetic_gguf_bytes(
            [
                ("general.architecture", "clip"),
                ("general.type", "mmproj"),
                ("clip.has_audio_encoder", True),
                ("general.languages", ["zh", "en", "ja"]),
            ],
            [("voice.warm_female.ref", (80, 120)), ("a.blk.0.weight", (512, 512))],
        )
    )
    rec_tts = gguf_svc.import_local_gguf(main_tts)
    assert rec_tts["capability"] == "tts"
    assert rec_tts["gguf_meta"]["context_length"] == 3072
    assert rec_tts["gguf_meta"]["languages"] == ["zh", "en", "ja"]
    assert "warm_female" in rec_tts["gguf_meta"]["embedded_voices"]

    # 2. 完全未知命名的 3D 视频扩散模型 + 同目录自定义命名 VAE 与 T5 编码器：靠 5D 张量与头信息全自动识别配对
    vid_dir = tmp_path / "custom_cinema_studio"
    vid_dir.mkdir()
    main_vid = vid_dir / "supernova_motion_q4_k.gguf"
    aux_vae = vid_dir / "cinema_decoder_f16.gguf"
    aux_te = vid_dir / "prompt_encoder_q4.gguf"
    main_vid.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "supernova_dit")],
            [("patch_embedding.weight", (2, 2, 2, 16, 1536)), ("blocks.0.attn.weight", (1536, 1536))],
        )
    )
    aux_vae.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "pig")],
            [("decoder.conv1.weight", (3, 3, 3, 16, 384))],
        )
    )
    aux_te.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "t5encoder")],
            [("enc.blk.0.attn_q.weight", (4096, 4096))],
        )
    )
    rec_vid = gguf_svc.import_local_gguf(main_vid)
    assert rec_vid["capability"] == "video_gen"
    assert rec_vid["vae_path"] == str(aux_vae.resolve())
    assert rec_vid["te_path"] == str(aux_te.resolve())
    assert rec_vid["te_kind"] == "t5xxl"
    assert rec_vid["gguf_meta"]["diffusion_layout"] == "standalone_dit"

    # 3. 未知命名的引导蒸馏生图模型：自动识别 guidance 张量标记
    img_dir = tmp_path / "custom_art"
    img_dir.mkdir()
    main_img = img_dir / "my_finetune_q8_0.gguf"
    main_img.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "custom_flow")],
            [("double_blocks.0.img_attn", (3072, 3072)), ("guidance_in.in_layer.weight", (256, 3072))],
        )
    )
    meta_img = inspect_gguf_file(main_img)
    assert meta_img["diffusion_layout"] == "standalone_dit"
    assert meta_img["has_guidance_embed"] is True
    rec_img = gguf_svc.import_local_gguf(main_img)
    assert rec_img["capability"] == "image_gen"

    # 4. 视频按秒数动态换算帧数与原生帧率（Wan 16fps 4k+1 vs LTX 24fps 8k+1）
    assert resolve_video_timing(rec_vid, duration_seconds=0.5) == (9, 16, 0.56)
    assert resolve_video_timing(rec_vid, duration_seconds=1.0) == (17, 16, 1.06)
    assert resolve_video_timing(rec_vid, duration_seconds=2.0) == (33, 16, 2.06)
    ltx_rec = {"id": "custom/ltxv:Q4", "model_path": str(main_vid), "gguf_meta": {"_probed": True, "architecture": "ltxv"}}
    assert resolve_video_timing(ltx_rec, duration_seconds=2.0) == (49, 24, 2.04)

    # 5. 验证 UI 自定义秒数控件与模型广场全列表滚动视口优先自动体积探测（突破原 10 条硬上限）
    page = _fake_page()
    view = LocalAiView(page, cfg)
    view._selected_model_id = rec_vid["id"]
    view._sync_composer_for_capability()
    assert view.video_gen_bar.visible is True
    view.video_frames_dropdown.value = "custom"
    view._on_video_duration_change()
    assert view.video_custom_sec_tf.visible is True
    assert _walk_layout_violations(view) == []

    fake_repos = [
        {"repo_id": f"org/model-{i:02d}-GGUF", "source": "modelscope", "capability": "chat", "rec_bytes": 0}
        for i in range(18)
    ]
    probe_order: list[str] = []
    batch_callbacks = 0

    def _fake_inspect(rid: str, *, source: str = "modelscope"):
        probe_order.append(rid)
        idx_num = int(rid.split("-")[1])
        return {"repo_id": rid, "source": source, "capability": "chat", "variants": [{"total_bytes": (idx_num + 1) * (1024 ** 3)}]}

    def _on_batch():
        nonlocal batch_callbacks
        batch_callbacks += 1

    with patch.object(gguf_svc, "inspect_repo_variants", side_effect=_fake_inspect):
        gguf_svc.enrich_repos_with_sizes(fake_repos, start_index=12, batch_size=5, on_updated=_on_batch)

    assert all(r["rec_bytes"] > 0 for r in fake_repos), "全部 18 个模型都应自动获取体积，不再卡在前 10 个"
    # 滚动到第 12 项附近时，第 12~16 项必须在第 0 项之前优先探测完成
    assert set(probe_order[:5]) == {f"org/model-{i:02d}-GGUF" for i in range(12, 17)}
    assert batch_callbacks >= 3

    # 6. 验证计算设备策略：默认跟随全局设置 (gpu_acceleration / gpu_device_id / onnx_cpu_threads)，同时支持强制覆盖
    eng = view.engine_service
    cfg.set_config_value("gpu_acceleration", False)
    cfg.set_config_value("onnx_cpu_threads", 6)
    p_cpu_from_global = eng.resolve_compute_policy()
    assert p_cpu_from_global["follows_global"] is True
    assert p_cpu_from_global["llama_use_gpu"] is False
    assert p_cpu_from_global["sd_use_gpu"] is False
    assert p_cpu_from_global["effective_ngl"] == 0
    assert p_cpu_from_global["effective_threads"] == 6

    cfg.set_config_value("gpu_acceleration", True)
    p_gpu_from_global = eng.resolve_compute_policy()
    assert p_gpu_from_global["use_gpu"] is True
    assert p_gpu_from_global["effective_ngl"] == 999

    # 强制纯 CPU 覆盖全局 GPU=True
    eng.save_global_launch_params({"device_mode": "cpu", "n_gpu_layers": 0})
    p_forced_cpu = eng.resolve_compute_policy()
    assert p_forced_cpu["use_gpu"] is False and p_forced_cpu["effective_ngl"] == 0

    # 强制显卡加速覆盖全局 GPU=False
    cfg.set_config_value("gpu_acceleration", False)
    eng.save_global_launch_params({"device_mode": "gpu", "n_gpu_layers": -1})
    p_forced_gpu = eng.resolve_compute_policy()
    assert p_forced_gpu["use_gpu"] is True

    # 7. 验证动态上下文长度：支持 0 (自动按模型原生上限)、128K/256K/1M、自定义 k/m 简写与按模型真实 context_length 生成档位
    from services.local_ai_engine_service import format_ctx_label, parse_ctx_size_input

    assert parse_ctx_size_input("0") == 0
    assert parse_ctx_size_input("native") == 0
    assert parse_ctx_size_input("96k") == 98304
    assert parse_ctx_size_input("256K") == 262144
    assert parse_ctx_size_input("1m") == 1048576
    assert format_ctx_label(40960) == "40K"
    assert format_ctx_label(262144) == "256K"
    assert format_ctx_label(1048576) == "1M"

    view.param_ctx_dropdown.value = "custom"
    view._on_ctx_preset_change()
    assert view.param_ctx_custom_tf.visible is True
    view.param_ctx_custom_tf.value = "192k"
    view._on_save_launch_params()
    assert eng.get_launch_params()["ctx_size"] == 196608
    assert _walk_layout_violations(view) == []

    # 8. 验证右上角模型选择器仅在「对话创作」显示，且作为对话级设置随历史对话独立记忆与自动切换
    view._switch_to_mode("market")
    assert view.model_dropdown.visible is False
    view._switch_to_mode("installed")
    assert view.model_dropdown.visible is False
    view._switch_to_mode("server")
    assert view.model_dropdown.visible is False
    view._switch_to_mode("studio")
    assert view.model_dropdown.visible is True

    # 对话 1 绑定生图模型并写入一条消息
    sess_img = view._current_session()
    view.model_dropdown.value = rec_img["id"]
    view._on_model_select(None)
    sess_img["messages"].append({"role": "user", "content": "画一座灯塔"})
    assert sess_img["model_id"] == rec_img["id"]
    assert view.image_gen_bar.visible is True

    # 新建对话 2 并切换为语音克隆模型
    view._on_new_session()
    sess_tts = view._current_session()
    assert sess_tts["id"] != sess_img["id"]
    view.model_dropdown.value = rec_tts["id"]
    view._on_model_select(None)
    assert sess_tts["model_id"] == rec_tts["id"]
    assert view.tts_bar.visible is True and view.image_gen_bar.visible is False

    # 切回对话 1：自动恢复生图模型与生图工具栏；再切回对话 2：自动恢复语音模型与语音工具栏
    view._select_session(sess_img["id"])
    assert view._selected_model_id == rec_img["id"]
    assert view.model_dropdown.value == rec_img["id"]
    assert view.image_gen_bar.visible is True and view.tts_bar.visible is False

    view._select_session(sess_tts["id"])
    assert view._selected_model_id == rec_tts["id"]
    assert view.model_dropdown.value == rec_tts["id"]
    assert view.tts_bar.visible is True and view.image_gen_bar.visible is False

    # 9. 验证删除对话时的产物与缩略图缓存清理逻辑（清理 ai_studio 专属产物与 .preview.png，绝不误删用户外部原图）
    out_studio = Path(cfg.get_output_dir()) / "ai_studio"
    out_studio.mkdir(parents=True, exist_ok=True)
    gen_vid_file = out_studio / "vid_test_1.mp4"
    gen_vid_prev = out_studio / "vid_test_1.preview.png"
    user_ext_photo = tmp_path / "my_family_photo.jpg"
    gen_vid_file.write_bytes(b"MP4_DATA")
    gen_vid_prev.write_bytes(b"PNG_CACHE")
    user_ext_photo.write_bytes(b"USER_ORIGINAL")

    sess_img["messages"].append({"role": "user", "content": "参考图", "images": [str(user_ext_photo)]})
    sess_img["messages"].append({"role": "assistant", "content": "", "video_path": str(gen_vid_file)})

    view._delete_session(sess_img["id"], delete_artifacts=True)
    assert not gen_vid_file.exists(), "ai_studio 内的生成视频应随对话一并清理"
    assert not gen_vid_prev.exists(), ".preview.png 预览缓存应自动清理"
    assert user_ext_photo.exists(), "用户自己的外部原图绝不可被删除"


def test_model_cache_reuse_and_storage_cleanup(tmp_path: Path):
    """验证 ONNX 模型优化缓存的跨次复用与 SettingsView 空间清理安全性。"""
    import time
    from utils.onnx_helper import create_onnx_session, create_session_options
    from services.gguf_model_service import GgufDownloadTask, GgufModelService
    from views.settings_view import SettingsView

    GgufModelService._instance = None
    cfg = _TempConfig(tmp_path)
    cfg.set_config_value("onnx_enable_model_cache", True)

    # 1. 验证 .optimized.onnx 首次写入与二次复用（不再每次重写覆盖）
    onnx_dir = cfg.get_models_dir() / "image_enhance" / "demo"
    onnx_dir.mkdir(parents=True, exist_ok=True)
    raw_model = onnx_dir / "sr.onnx"
    raw_model.write_bytes(b"X" * 256)
    opt_model = onnx_dir / "sr.optimized.onnx"

    opts_first = create_session_options(enable_model_cache=True, model_path=raw_model)
    assert opts_first.optimized_model_filepath == str(opt_model)

    # 模拟首次加载后 ORT 已生成 .optimized.onnx
    time.sleep(0.02)
    opt_model.write_bytes(b"O" * 512)
    opts_second = create_session_options(enable_model_cache=True, model_path=raw_model)
    assert opts_second.optimized_model_filepath == ""

    loaded_paths: list[str] = []

    class _DummyOrtSession:
        def __init__(self, path_str, sess_options=None, providers=None):
            loaded_paths.append(path_str)

    with patch("onnxruntime.InferenceSession", side_effect=_DummyOrtSession):
        # .optimized.onnx 只供 CPU 复用，GPU 使用对应后端的原生缓存。
        create_onnx_session(model_path=raw_model, config_service=cfg, enable_model_cache=True, use_gpu=False)
    assert loaded_paths == [str(opt_model)], "存在新鲜 .optimized.onnx 时应直接加载优化后文件复用"

    # 2. 构造完整数据目录（含正式模型、CoreML 编译缓存、孤儿 .part、暂停中续传 .part、temp 与 output）
    cml_cache = onnx_dir / ".coreml_cache" / "sr_h256_w256"
    cml_cache.mkdir(parents=True, exist_ok=True)
    (cml_cache / "model.mil").write_bytes(b"M" * 1024)
    fused_onnx = onnx_dir / ".sr.cml_fused_v1.onnx"
    fused_onnx.write_bytes(b"F" * 300)

    gguf_svc = GgufModelService.instance(cfg)
    orphan_dir = gguf_svc.models_root / "author__orphan-model"
    orphan_dir.mkdir(parents=True, exist_ok=True)
    orphan_part = orphan_dir / "weights.gguf.part"
    orphan_part.write_bytes(b"P" * 2048)

    paused_dir = gguf_svc.models_root / "author__paused-model"
    paused_dir.mkdir(parents=True, exist_ok=True)
    paused_part = paused_dir / "resumable.gguf.part"
    paused_part.write_bytes(b"R" * 4096)
    gguf_svc.tasks["author/paused-model:Q4_K_M"] = GgufDownloadTask(
        task_id="t1",
        model_id="author/paused-model:Q4_K_M",
        title="paused",
        state="paused",
        total_bytes=8192,
    )

    temp_file = cfg.get_temp_dir() / "frame_buf_01.png"
    temp_file.write_bytes(b"T" * 600)
    out_file = cfg.get_output_dir() / "final_video.mp4"
    out_file.write_bytes(b"V" * 1500)

    # 实例化轻量 SettingsView 绑定调用扫描与清理
    sv = object.__new__(SettingsView)
    sv.config_service = cfg
    sv._page = None
    sv._saved_page = None

    stats = sv.scan_storage_usage()
    assert stats["temp_bytes"] == 2048 + 600
    assert stats["model_cache_bytes"] == 512 + 1024 + 300
    assert stats["output_bytes"] == 1500
    assert stats["formal_models_bytes"] >= 256 + 4096

    # 先仅清理临时与残留分片：孤儿 .part 和 temp 消失，编译缓存与暂停中 .part 完好保留
    res_temp = sv.cleanup_storage_caches(clean_temp=True, clean_model_cache=False)
    assert res_temp["freed_bytes"] == 2648
    assert not orphan_part.exists()
    assert not temp_file.exists()
    assert paused_part.exists(), "暂停待续传的下载分片绝不可被误删"
    assert opt_model.exists() and cml_cache.exists()

    # 再清理模型编译缓存：.coreml_cache / .optimized.onnx / .cml_fused_v1.onnx 清理，正式模型与输出保留
    res_cache = sv.cleanup_storage_caches(clean_temp=False, clean_model_cache=True)
    assert res_cache["freed_bytes"] == 512 + 1024 + 300
    assert not opt_model.exists()
    assert not cml_cache.exists()
    assert not fused_onnx.exists()
    assert raw_model.exists(), "正式模型权重必须完好保留"
    assert out_file.exists(), "用户输出目录文件必须完好保留"


def test_chat_window_reuses_bubbles_and_preserves_history(tmp_path: Path) -> None:
    cfg = _TempConfig(tmp_path)
    page = _fake_page()
    page.session = None
    view = LocalAiView(page, cfg)
    session = view._current_session()
    messages = session["messages"]
    messages.extend({"role": "user", "content": str(i)} for i in range(1000))
    with patch.object(view, "_build_message_bubble", wraps=view._build_message_bubble) as build:
        view._render_current_conversation()
        assert build.call_count == 24
        first = list(view.messages_col.controls)
        assert view._chat_range.value == "977–1000 / 1000"
        messages.append({"role": "assistant", "content": "latest", "thinking": "thought " * 2000})
        view._render_current_conversation()
        assert build.call_count == 25
        assert all(a is b for a, b in zip(first[1:], view.messages_col.controls[:-1]))
        assert len(view._chat_rows) == len(view.messages_col.controls) == 24
        # 折叠的推理内容不进入发往 Flutter 的控件树。
        thought = view.messages_col.controls[-1].content.controls[0].content.controls[1]
        button, body = thought.controls
        assert body.content is None
        button.on_click(None)
        assert body.visible and len(body.content.value) > 10000
        button.on_click(None)
        assert body.content is None
        messages[-2]["content"] = "changed in place"
        view._render_current_conversation()
        assert build.call_count == 26
    # 浏览窗口不能改变持久化内容或会话总条数。
    view._move_chat_window(-1)
    assert len(messages) == 1001
    view.engine_service.save_sessions([session])
    saved = view.engine_service.load_sessions()[0]["messages"]
    assert len(saved) == 1001 and saved[0]["content"] == "0" and saved[-1]["content"] == "latest"
    view._on_new_session()
    assert not view._chat_nav.visible and not view._chat_rows and not view.messages_col.controls
    view._select_session(session["id"])
    assert view._chat_visible_end == 1001 and len(view._chat_rows) == 24


@pytest.mark.asyncio
async def test_chat_window_edges_and_live_read_position(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    page = _fake_page()
    page.session = None
    view = LocalAiView(page, _TempConfig(tmp_path))
    session = view._current_session()
    messages = session["messages"]
    messages.extend({"role": "user", "content": str(i)} for i in range(61))
    live = ft.Container(content=ft.Text("streaming"))
    view._active_live_state = {"session_id": session["id"], "card": live}
    view._set_generating_ui(True)
    view._render_current_conversation(latest=True)
    initial = list(view.messages_col.controls)
    assert initial[-1] is live
    assert not view.messages_col.auto_scroll

    async def settle():
        fn, *args = page.run_task.call_args.args
        await fn(*args)

    with patch.object(view.messages_col, "scroll_to", new_callable=AsyncMock) as scroll:
        # Flet 节流后最后一帧可能只有 END 通知，没有 scroll_delta。
        view._on_messages_scroll(SimpleNamespace(pixels=3, max_scroll_extent=1800, scroll_delta=-9))
        view._on_messages_scroll(SimpleNamespace(pixels=0, max_scroll_extent=1800, event_type=ft.ScrollType.END))
        assert view._chat_visible_end == 49 and not view._follow_chat_bottom
        assert len(view.messages_col.controls) == 24 and view.messages_col.controls[12] is initial[0]
        await settle()
        scroll.assert_awaited_with(scroll_key=initial[0].key, duration=0)
        for i, control in enumerate(view.messages_col.controls):
            control._chat_height = 40 + i
        view._on_messages_scroll(SimpleNamespace(pixels=1800, max_scroll_extent=1800, scroll_delta=8))
        await settle()
        scroll.assert_awaited_with(offset=1800 - sum(50 + i for i in range(12)), duration=0)
        assert view._chat_visible_end == 61 and view.messages_col.controls[-1] is live

        # 回复完成时不把正在回看的用户强行拉到底部；回到最新后可看到最终回复。
        view._move_chat_window(-1)
        await settle()
        older = list(view.messages_col.controls)
        messages.append({"role": "assistant", "content": "final answer"})
        view._finish_live_reply()
        assert view._chat_visible_end == 49
        assert all(a is b for a, b in zip(view.messages_col.controls, older))
        view._move_chat_window(0)
        await settle()
        assert view._follow_chat_bottom and view._chat_visible_end == 62
        assert view._chat_window_end is None and view.messages_col.controls[-1] is not live
        scroll.assert_awaited_with(offset=-1, duration=0)

        # 防止上一会话的排队滚动跳转误作用到新会话。
        view._move_chat_window(-1)
        delayed = page.run_task.call_args.args
        view._on_new_session()
        scroll.reset_mock()
        await delayed[0](*delayed[1:])
        scroll.assert_not_awaited()


def test_streaming_warm_session_tab_persistence_and_io_modalities(tmp_path: Path):
    """验证热加载连续对话不闪准备条、切页不断流、顶栏等高以及真实输入输出模态校准。"""
    from services.gguf_model_service import _is_auxiliary_repo, resolve_model_io_modalities

    GgufModelService._instance = None
    LocalAiEngineService._instance = None
    cfg = _TempConfig(tmp_path)

    # 1. 验证仓库名称与文件树多模态校准（无 mmproj 的 Qwen4/Gemma 量化仓库不再误标视觉；过滤 DFlash/LoRA）
    assert infer_repo_capability("someone/Qwen4_35B_A3B", ["image-text-to-text"]) == "chat"
    assert infer_repo_capability("Qwen/Qwen2.5-VL-7B-Instruct-GGUF") == "vision"
    assert _is_auxiliary_repo("dzannotti/dzannotti-Qwen4-35B-A3B-DFlash2") is True
    assert _is_auxiliary_repo("user/Qwen4-35B-A3B-hereti-trial29-lora") is True

    io_text_only = resolve_model_io_modalities(
        {"repo_id": "someone/Qwen4_35B_A3B", "capability": "vision", "has_mmproj": False, "_size_probed": True}
    )
    assert io_text_only["inputs"] == ["文字"] and io_text_only["outputs"] == ["文字"]

    io_vlm = resolve_model_io_modalities(
        {"repo_id": "unsloth/Qwen3.5-0.8B-GGUF", "capability": "vision", "has_mmproj": True, "_size_probed": True}
    )
    assert io_vlm["inputs"] == ["文字", "图片", "视频"] and io_vlm["outputs"] == ["文字"]

    io_t2v = resolve_model_io_modalities({"repo_id": "calcuis/wan-1.3b-gguf", "title": "wan2.1_t2v_1.3b", "capability": "video_gen"})
    assert io_t2v["inputs"] == ["文字"] and io_t2v["outputs"] == ["视频"]

    io_clone = resolve_model_io_modalities({"repo_id": "ggml-org/chatterbox-GGUF", "capability": "tts"})
    io_kokoro = resolve_model_io_modalities({"repo_id": "ggml-org/Kokoro-82M-GGUF", "capability": "tts"})
    assert io_clone["inputs"] == ["文字", "语音"] and io_clone["outputs"] == ["语音"]
    assert io_kokoro["inputs"] == ["文字"] and io_kokoro["outputs"] == ["语音"]

    # 2. 验证顶栏固定 36px 等高、已常驻模型连续对话免“准备模型”加载条、切页返回保留实时流式卡片
    gguf_svc = GgufModelService.instance(cfg)
    eng_svc = LocalAiEngineService.instance(cfg)
    chat_gguf = tmp_path / "Qwen3-Fast.gguf"
    chat_gguf.write_bytes(b"GGUF_MOCK")
    rec = gguf_svc.import_local_gguf(chat_gguf, capability="chat")

    page = MagicMock()
    page.theme_mode = ft.ThemeMode.DARK
    page.session = None
    view = LocalAiView(page, cfg)
    top_bar_ctrl = view.content.controls[0]
    assert top_bar_ctrl.height == 36

    # 走一次真实启动参数解析，模拟已就绪的后台进程，后续追问应复用它。
    mock_proc = MagicMock()
    mock_proc.poll.return_value = None
    mock_proc.stderr = io.BytesIO()
    with (
        patch.object(eng_svc, "_resolve_engine_binary", return_value=tmp_path / "llama-server"),
        patch("services.local_ai_engine_service.subprocess.Popen", return_value=mock_proc),
        patch("services.local_ai_engine_service.httpx.Client") as client,
        patch("services.gguf_model_service.detect_hardware_budget", return_value={}),
    ):
        client.return_value.__enter__.return_value.get.return_value.status_code = 200
        eng_svc.load_model(rec)
    device = "Vulkan0 · NVIDIA GeForce RTX 4070 · GPU 41/41 层"
    eng_svc._loaded_model["llama_device_summary"] = device

    stream_gate = threading.Event()
    chunk_pushed = threading.Event()
    long_answer = "完整长回复" * 1200

    def _fake_stream(msgs, *, on_chunk=None, **kw):
        if on_chunk:
            on_chunk({"thinking": "先梳理要点", "answer": "", "ttft_ms": 18.0, "tps": 42.0})
            on_chunk({"thinking": "先梳理要点", "answer": long_answer, "ttft_ms": 18.0, "tps": 45.0})
            chunk_pushed.set()
        stream_gate.wait(timeout=3.0)
        return {
            "thinking": "先梳理要点",
            "answer": long_answer,
            "svg_code": "",
            "ttft_ms": 18.0,
            "tps": 45.0,
            "tokens": 20,
        }

    with (
        patch.object(view, "_ensure_engine_installed_blocking") as install,
        patch.object(view, "_refresh_market_feed"),
        patch.object(view, "_safe_update_many", wraps=view._safe_update_many) as patches,
        patch.object(eng_svc, "_resolve_engine_binary", side_effect=AssertionError("不应重启模型")) as resolve,
        patch.object(eng_svc, "unload_model") as unload,
        patch.object(eng_svc, "stream_chat_completion", side_effect=_fake_stream),
    ):
        view.prompt_input.value = "连续追问第二轮"
        view._on_send_click(None)

        # 热态追问：进度条初始即隐藏，绝不触发重新加载模型
        live_card = view._active_live_state["card"]
        live_col = live_card.content.controls[0].content
        assert live_col.controls[1].visible is False
        assert chunk_pushed.wait(timeout=2.0)
        install.assert_not_called()
        resolve.assert_not_called()
        assert view.load_btn.disabled
        view._on_toggle_load_click()
        unload.assert_not_called()
        view._use_installed_model("other")
        assert view._selected_model_id == rec["id"]
        assert live_col.controls[-1].value == "…" + long_answer[-4096:]
        assert any(call.args[0][0] is live_card for call in patches.call_args_list if call.args[0])
        assert live_card.content.controls[1].content.value == f"45.0 tokens/s · {device}"
        assert device in view._format_compute_policy_summary()

        # 流式过程中切换至「模型广场」再切回「对话创作」，实时回复卡片不丢失、不断流
        view._switch_to_mode("market")
        assert top_bar_ctrl.height == 36
        view._switch_to_mode("studio")
        assert view.messages_col.controls[-1] is live_card
        assert live_col.controls[-1].value == "…" + long_answer[-4096:]

        stream_gate.set()
        for _ in range(40):
            if not view._is_generating:
                break
            time.sleep(0.03)

    assert view._is_generating is False
    assert not view.load_btn.disabled
    assert view._active_live_state is None
    completed = view._current_session()["messages"][-1]
    assert completed["content"] == long_answer
    assert device in view._format_ai_footer_metrics(completed)
    eng_svc._llama_proc = None
    eng_svc._loaded_model = None


def test_local_agent_harness_mtools_dispatch_loop_guards_confirm_and_mcp(tmp_path: Path) -> None:
    import json as _json
    from PIL import Image

    from services.gguf_model_service import GgufModelService
    from services.local_ai_agent_harness import (
        AGENT_CORE_TOOLS,
        LocalAgentHarness,
        build_cua_driver_mcp_preset,
        detect_tail_repetition,
        extract_inline_tool_calls,
        repair_llm_json,
    )
    from services.local_ai_engine_service import LocalAiEngineService
    from views.ai.local_ai_view import LocalAiView

    # 1. 容错 JSON 修复、内联双协议工具提取与流式复读截断检测
    assert repair_llm_json("```json\n{\"tool_id\": \"image.compress\", \"quality\": 80,}\n```") == {
        "tool_id": "image.compress",
        "quality": 80,
    }
    cleaned_qwen, calls_qwen = extract_inline_tool_calls(
        '让我先搜一下工具。\n<tool_call>\n{"name": "mtools_search", "arguments": {"query": "压缩"}}\n</tool_call>'
    )
    assert cleaned_qwen == "让我先搜一下工具。"
    assert len(calls_qwen) == 1 and calls_qwen[0]["function"]["name"] == "mtools_search"

    cleaned_dsml, calls_dsml = extract_inline_tool_calls(
        '好的\n<｜DSML｜function_calls><｜DSML｜invoke name="fs_read_file">'
        '<｜DSML｜parameter name="path">notes.md</｜DSML｜parameter>'
        '<｜DSML｜parameter name="limit_lines">20</｜DSML｜parameter>'
        "</｜DSML｜invoke></｜DSML｜function_calls>"
    )
    assert cleaned_dsml == "好的"
    assert len(calls_dsml) == 1
    assert calls_dsml[0]["function"]["name"] == "fs_read_file"
    assert _json.loads(calls_dsml[0]["function"]["arguments"]) == {"path": "notes.md", "limit_lines": 20}

    repeated_tail = "正常开头说明。\n" + "".join(
        f"#### 2.{i} 创建配置文件 config.yaml 并写入默认监听端口参数与日志级别设置说明段落内容补充文本。\n"
        for i in range(1, 7)
    )
    trimmed = detect_tail_repetition(repeated_tail, min_unit=40, max_unit=200, repeats=4)
    assert trimmed is not None and len(trimmed) < len(repeated_tail)

    # 2. 核心 Tools Schema 字节级稳定校验（8 个固定原语）
    assert len(AGENT_CORE_TOOLS) == 8
    frozen_schema_bytes = _json.dumps(AGENT_CORE_TOOLS, sort_keys=True, ensure_ascii=False)

    cfg = _TempConfig(tmp_path)
    eng_svc = LocalAiEngineService(cfg)
    harness = LocalAgentHarness(eng_svc, cfg)

    src_img = tmp_path / "sample_input.png"
    Image.new("RGB", (64, 64), color=(60, 120, 210)).save(src_img)

    # 3. 验证渐进式工具发现 (mtools_search -> 幂等重复跳过 -> mtools_invoke 真实压缩图片 -> 沙箱写文件 -> 审批执行 Python)
    scripted_rounds = [
        # Round 1: 搜索压缩工具 + 重复搜索同参数（验证幂等去重）
        {
            "thinking": "先查图片压缩的 tool_id",
            "answer": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "mtools_search", "arguments": '{"query": "image.compress"}'}},
                {"id": "c2", "type": "function", "function": {"name": "mtools_search", "arguments": '{"query": "image.compress"}'}},
            ],
            "tokens": 25,
        },
        # Round 2: 调用真实 MTools 图片压缩 + 写入会话专属沙箱报告（自动放行）
        {
            "thinking": "",
            "answer": (
                '<tool_call>'
                + _json.dumps({
                    "name": "mtools_invoke",
                    "arguments": {"tool_id": "image.compress", "params": {"file_path": str(src_img), "quality": 75}},
                }, ensure_ascii=False)
                + "</tool_call>\n"
                + '<tool_call>{"name": "fs_write_or_patch", "arguments": {"path": "summary.md", "content": "# 处理记录\\n已完成压缩\\n"}}</tool_call>'
            ),
            "tool_calls": [],
            "tokens": 35,
        },
        # Round 3: 请求执行高危 Python 脚本生成 CSV（触发气泡内确认 -> allow_session）
        {
            "thinking": "",
            "answer": "",
            "tool_calls": [
                {
                    "id": "c5",
                    "type": "function",
                    "function": {
                        "name": "exec_command",
                        "arguments": _json.dumps({
                            "kind": "python",
                            "code": "from pathlib import Path\nPath('stats.csv').write_text('k,v\\nok,1\\n', encoding='utf-8')\nprint('CSV_READY')",
                        }),
                    },
                }
            ],
            "tokens": 30,
        },
        # Round 4: 同一会话第二次执行 Python（验证 allow_session 免二次弹窗）
        {
            "thinking": "",
            "answer": "",
            "tool_calls": [
                {
                    "id": "c6",
                    "type": "function",
                    "function": {"name": "exec_command", "arguments": '{"kind": "python", "code": "print(21 * 2)"}'},
                }
            ],
            "tokens": 18,
        },
        # Round 5: 汇总输出最终自然语言回复
        {
            "thinking": "",
            "answer": "图片已压缩完成，并生成了统计表 stats.csv（计算结果 42）。",
            "tool_calls": [],
            "tokens": 22,
        },
    ]
    call_idx = 0
    confirm_prompts: list[str] = []

    def _mock_stream(msgs, *, tools=None, **kw):
        nonlocal call_idx
        if tools is not None:
            assert _json.dumps(tools, sort_keys=True, ensure_ascii=False) == frozen_schema_bytes
        out = dict(scripted_rounds[call_idx])
        call_idx += 1
        out.setdefault("svg_code", "")
        out.setdefault("ttft_ms", 12.0)
        out.setdefault("tps", 50.0)
        return out

    def _auto_approve_session(ticket):
        confirm_prompts.append(f"{ticket.tool_name}:{ticket.category_key}")
        harness.broker.resolve(ticket.ticket_id, "allow_session")

    with patch.object(eng_svc, "stream_chat_completion", side_effect=_mock_stream):
        turn_res = harness.run_turn(
            [{"role": "user", "content": "帮我压缩这张图并生成一份统计 CSV"}],
            session_id="sess_agent_1",
            on_confirm_request=_auto_approve_session,
        )

    assert "图片已压缩完成" in turn_res["answer"]
    steps = turn_res["agent_steps"]
    assert len(steps) == 6
    assert steps[0]["status"] == "ok"
    assert steps[1]["status"] == "skipped"  # 第二次重复只读搜索自动防抖跳过
    assert steps[2]["status"] == "ok" and "已生成" in steps[2]["detail"]
    assert steps[3]["status"] == "ok"
    assert steps[4]["status"] == "ok"
    assert steps[5]["status"] == "ok"
    assert confirm_prompts == ["exec_command:exec:python"]  # 第二次同会话 Python 未重复弹窗
    assert len(turn_res["artifacts"]["images"]) == 1
    assert Path(turn_res["artifacts"]["images"][0]).is_file()
    assert any(p.endswith("stats.csv") for p in turn_res["artifacts"]["files"])

    # 4. 验证用户拒绝外部文件修改时的安全拦截
    ext_file = tmp_path / "outside_secret.txt"
    ext_file.write_text("KEEP_ME", encoding="utf-8")
    deny_rounds = [
        {
            "thinking": "",
            "answer": "",
            "tool_calls": [
                {
                    "id": "d1",
                    "type": "function",
                    "function": {
                        "name": "fs_write_or_patch",
                        "arguments": _json.dumps({"path": str(ext_file), "content": "OVERWRITTEN"}),
                    },
                }
            ],
            "tokens": 15,
        },
        {"thinking": "", "answer": "好的，已按你的意愿取消修改外部文件。", "tool_calls": [], "tokens": 12},
    ]
    d_idx = 0

    def _mock_deny_stream(msgs, **kw):
        nonlocal d_idx
        r = dict(deny_rounds[d_idx])
        d_idx += 1
        r.setdefault("svg_code", "")
        return r

    with patch.object(eng_svc, "stream_chat_completion", side_effect=_mock_deny_stream):
        deny_res = harness.run_turn(
            [{"role": "user", "content": "修改外部文件"}],
            session_id="sess_deny",
            on_confirm_request=lambda t: harness.broker.resolve(t.ticket_id, "deny"),
        )
    assert deny_res["agent_steps"][0]["status"] == "denied"
    assert ext_file.read_text(encoding="utf-8") == "KEEP_ME"

    # 5. 验证外部 MCP 管理、Cua Driver 预设与 UI 完整渲染无布局违规
    preset = build_cua_driver_mcp_preset()
    assert preset["id"] == "cua-driver" and preset["args"] == ["mcp"]
    harness.external_mcp.upsert_server({**preset, "enabled": True})
    with (
        patch.object(
            harness.external_mcp,
            "list_tools",
            return_value=[{"name": "list_windows", "description": "List desktop windows", "input_schema": {"type": "object"}}],
        ),
        patch.object(
            harness.external_mcp,
            "call_tool",
            return_value={"ok": True, "server": "cua-driver", "tool": "list_windows", "output": "MTools (Flet)"},
        ),
    ):
        disc = harness._exec_mcp_discover({"server": "cua-driver"})
        assert disc["ok"] is True and disc["total_tools"] == 1
        # list_windows 属于只读前缀，免确认直通
        tier, *_ = harness._classify_call_risk("mcp_call", {"server": "cua-driver", "tool": "list_windows"}, "s1")
        assert tier == "read"
        # click 属于副作用动作，默认需确认
        tier_click, *_ = harness._classify_call_risk("mcp_call", {"server": "cua-driver", "tool": "click"}, "s1")
        assert tier_click == "confirm"
        mcp_out = harness._exec_mcp_call({"server": "cua-driver", "tool": "list_windows", "arguments": {}})
        assert mcp_out["ok"] is True and "MTools" in mcp_out["output"]

    gguf_svc = GgufModelService.instance(cfg)
    dummy_gguf = tmp_path / "Qwen3-Agent.gguf"
    dummy_gguf.write_bytes(b"GGUF_WEIGHTS")
    gguf_svc.import_local_gguf(dummy_gguf, capability="chat")

    page = _fake_page()
    view = LocalAiView(page, cfg)
    assert not hasattr(view, "agent_chip")  # 对话模型默认直走 Agent，底部不再保留多余开关

    # 渲染带步骤轨迹与生成文件卡片的历史气泡，以及切换至服务设置页做全树布局走查
    view._current_session()["messages"].append({
        "role": "assistant",
        "model": "Qwen3-Agent",
        "content": turn_res["answer"],
        "agent_steps": turn_res["agent_steps"],
        "image_path": turn_res["artifacts"]["images"][0],
        "agent_files": turn_res["artifacts"]["files"],
    })
    view._render_current_conversation()
    assert _walk_layout_violations(view) == []

    view._switch_to_mode("server")
    view._on_add_cua_driver_mcp(None)
    assert any(s["id"] == "cua-driver" for s in view.agent_harness.external_mcp.list_servers())
    assert _walk_layout_violations(view) == []


def test_unfinished_download_persistence_orphan_part_recovery_and_market_search_box(tmp_path: Path) -> None:
    import json as _json

    from services.gguf_model_service import GgufModelService
    from views.ai.local_ai_view import LocalAiView

    cfg = _TempConfig(tmp_path)
    models_root = cfg.get_data_dir() / "models" / "gguf"

    # 1. 模拟磁盘上存在一个持久化未完成任务 + 一个历史孤立 .gguf.part 分片
    slug_persisted = "Qwen__Qwen3-4B-GGUF"
    part_persisted = models_root / slug_persisted / "Qwen3-4B-Q4_K_M.gguf.part"
    part_persisted.parent.mkdir(parents=True, exist_ok=True)
    part_persisted.write_bytes(b"P" * (2 * 1024 * 1024))
    (models_root / "download_tasks.json").write_text(
        _json.dumps([
            {
                "task_id": "t_persisted",
                "model_id": "Qwen/Qwen3-4B-GGUF:Q4_K_M",
                "title": "Qwen3-4B-GGUF (Q4_K_M)",
                "state": "paused",
                "downloaded_bytes": 2 * 1024 * 1024,
                "total_bytes": 10 * 1024 * 1024,
                "repo_id": "Qwen/Qwen3-4B-GGUF",
                "quant": "Q4_K_M",
                "source": "modelscope",
                "capability": "chat",
                "variant": {
                    "quant": "Q4_K_M",
                    "total_bytes": 10 * 1024 * 1024,
                    "files": [{"path": "Qwen3-4B-Q4_K_M.gguf", "size": 10 * 1024 * 1024}],
                },
                "part_files": [str(part_persisted)],
            }
        ], ensure_ascii=False),
        encoding="utf-8",
    )

    slug_orphan = "markldn__Unlimited-SVG-GGUF"
    part_orphan = models_root / slug_orphan / "Unlimited-SVG-Q8_0.gguf.part"
    part_orphan.parent.mkdir(parents=True, exist_ok=True)
    part_orphan.write_bytes(b"O" * (1024 * 1024))

    svc = GgufModelService.instance(cfg)
    unfinished = svc.list_unfinished_tasks()
    unfinished_ids = {t.model_id for t in unfinished}
    assert "Qwen/Qwen3-4B-GGUF:Q4_K_M" in unfinished_ids
    assert "markldn/Unlimited-SVG-GGUF:Q8_0" in unfinished_ids

    # 2. 验证「对话创作」顶栏提示胶囊可见、点击直达「我的模型」展示下载管理卡片
    page = _fake_page()
    view = LocalAiView(page, cfg)
    assert view.top_dl_pill_btn.visible is True
    assert "2 项下载待续传" in view._top_dl_txt.value

    view.top_dl_pill_btn.on_click(None)
    assert view._active_mode == "installed"
    assert view.installed_list_col.visible is True
    assert view.installed_empty_box.visible is False
    assert _walk_layout_violations(view) == []

    # 3. 验证模型广场统一 36dp 等高搜索框焦点态与清空交互无任何布局违规
    view._switch_to_mode("market")
    assert view.market_search_box.height == 36
    view._set_market_search_focus(True)
    view.market_search_tf.value = "qwen"
    view._on_market_search_change(None)
    assert view._clear_search_btn.visible is True
    if view._search_debounce_timer is not None:
        view._search_debounce_timer.cancel()
    view._set_market_search_focus(False)
    assert _walk_layout_violations(view) == []

    # 4. 验证清理缓存彻底删除 .part 临时文件与空目录
    view._switch_to_mode("installed")
    view._on_discard_download("markldn/Unlimited-SVG-GGUF:Q8_0")
    assert not part_orphan.exists()
    assert not part_orphan.parent.exists()
    view._on_discard_download("Qwen/Qwen3-4B-GGUF:Q4_K_M")
    assert not part_persisted.exists()
    assert svc.list_unfinished_tasks() == []
    assert view.top_dl_pill_btn.visible is False


def test_shared_ngram_split_pairing_and_accurate_load_error_diagnosis(tmp_path: Path) -> None:
    import pytest

    from services.gguf_model_service import GgufModelService, check_missing_gguf_shards
    from services.local_ai_engine_service import EngineUpgradeRequiredError, LocalAiEngineService
    from views.ai.local_ai_view import LocalAiView

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService(cfg)

    # 1. 验证类似 ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF 的共享 ngram 词表自动补齐为第 2 分卷，且不把 ngram 当成独立模型
    fake_remote_files = [
        {"path": "Qwen4-35B-A3B-GSQ-RCO-IQ2_S-00001-of-00002.gguf", "size": 13_000_000_000, "sha256": "s1"},
        {"path": "mmproj-Qwen4-35B-A3B-BF16.gguf", "size": 900_000_000, "sha256": "m1"},
        {"path": "ngram/Qwen4-35B-A3B-ngram-BF16.gguf", "size": 40_000_000_000, "sha256": "nb"},
        {"path": "ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf", "size": 21_000_000_000, "sha256": "nq"},
    ]
    with patch.object(svc, "_list_remote_repo_files", return_value=("modelscope", fake_remote_files)):
        detail = svc.inspect_repo_variants("ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF")

    assert len(detail["variants"]) == 1
    v0 = detail["variants"][0]
    assert v0["quant"] == "IQ2_S"
    assert len(v0["files"]) == 2
    assert v0["files"][1]["path"] == "ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf"
    assert v0["files"][1]["save_as"] == "Qwen4-35B-A3B-GSQ-RCO-IQ2_S-00002-of-00002.gguf"

    # 2. 验证缺失第 2 分卷时精准报错提示「补全分卷」，绝不误触发 EngineUpgradeRequiredError 弹窗
    incomplete_dir = cfg.get_data_dir() / "models" / "gguf" / "ISTA-DASLab__Qwen4"
    incomplete_dir.mkdir(parents=True, exist_ok=True)
    shard1 = incomplete_dir / "Qwen4-IQ2_S-00001-of-00002.gguf"
    shard1.write_bytes(b"SHARD1_ONLY")
    assert check_missing_gguf_shards(str(shard1)) == ["Qwen4-IQ2_S-00002-of-00002.gguf"]

    svc._save_installed_raw([
        {
            "id": "ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF:IQ2_S",
            "title": "Qwen4-35B-A3B-GSQ-RCO-GGUF (IQ2_S)",
            "repo_id": "ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF",
            "source": "modelscope",
            "capability": "vision",
            "quant": "IQ2_S",
            "model_path": str(shard1),
            "shard_paths": [str(shard1)],
            "size_bytes": shard1.stat().st_size,
            "managed": True,
        }
    ])
    models = svc.list_installed_models()
    assert models[0]["missing_shards"] == ["Qwen4-IQ2_S-00002-of-00002.gguf"]

    with pytest.raises(RuntimeError) as exc_info:
        eng.load_model(models[0])
    assert not isinstance(exc_info.value, EngineUpgradeRequiredError)
    assert "补全分卷" in str(exc_info.value)

    page = _fake_page()
    view = LocalAiView(page, cfg)
    view._switch_to_mode("installed")
    assert _walk_layout_violations(view) == []


def test_model_dialog_preserves_hidden_launch_options(tmp_path: Path) -> None:
    cfg = _TempConfig(tmp_path)
    model = tmp_path / "local-model.gguf"
    model.write_bytes(b"GGUF")
    rec = GgufModelService.instance(cfg).import_local_gguf(model, capability="chat")
    page = _fake_page()
    view = LocalAiView(page, cfg)
    eng = view.engine_service
    prior = {"threads": 3, "parallel": 2, "temperature": 0.1, "device_mode": "gpu", "n_gpu_layers": -1}
    eng.save_model_override(rec["id"], prior)
    view._open_model_params_dialog(rec)
    dialog = page.show_dialog.call_args.args[0]
    assert _walk_layout_violations(dialog) == []
    layers = next(c for c in dialog.content.content.controls if isinstance(c, ft.TextField) and "GPU" in str(c.label))
    save = dialog.actions[0].controls[-1].controls[-1]
    layers.value = "0"
    save.on_click(None)
    assert eng.resolve_compute_policy(rec["id"])["ngl_cli"] == "0"
    assert eng.get_model_override(rec["id"]) == {"threads": 3, "parallel": 2, "temperature": 0.1, "n_gpu_layers": 0}


def test_llama_auto_budget_and_cancel_during_reload(tmp_path: Path) -> None:
    from services._local_ai_engine.llama_runtime_mixin import _llama_auto_args

    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService(cfg)
    main = tmp_path / "Llama-00001-of-00002.gguf"
    main.write_bytes(_build_synthetic_gguf_bytes([("general.architecture", "llama")], []))
    (tmp_path / "Llama-00002-of-00002.gguf").write_bytes(b"x" * 1024 * 1024)
    mm = tmp_path / "mmproj.gguf"
    mm.write_bytes(b"mmproj")
    rec = {"id": "test-llama", "model_path": str(main), "mmproj_path": str(mm), "capability": "vision"}
    # 余量边界处应统计第二卷。显存充足或显式指定设备时不改变用户的分配方案。
    with patch("services.gguf_model_service.detect_hardware_budget") as budget:
        budget.return_value = {"vram_gb": 8, "free_vram_gb": 6}
        assert _llama_auto_args(main, str(mm), 0, set()) == []
        budget.return_value = {"vram_gb": 8, "free_vram_gb": 2.0005}
        assert "--no-mmproj-offload" in _llama_auto_args(main, str(mm), 0, set())
        assert not _llama_auto_args(main, str(mm), 0, {"--device"})
        assert "--no-mmproj-offload" not in _llama_auto_args(main, "", 0, set())

    eng.save_global_launch_params({"device_mode": "gpu", "n_gpu_layers": -1})
    eng.save_model_override(rec["id"], {"n_gpu_layers": 0})
    assert eng.resolve_compute_policy(rec["id"])["ngl_cli"] == "0"
    assert eng.resolve_compute_policy("other")["ngl_cli"] == "999"
    eng.save_global_launch_params({"device_mode": "cpu", "n_gpu_layers": 0})
    eng.save_model_override(rec["id"], {"n_gpu_layers": 7})
    assert eng.resolve_compute_policy(rec["id"])["ngl_cli"] == "7"

    cancelled = threading.Event()
    proc = MagicMock()
    proc.poll.return_value = None
    proc.stderr = io.BytesIO()

    def stop_at_ready(url):
        cancelled.set()
        return MagicMock(status_code=200)

    with (
        patch.object(eng, "_resolve_engine_binary", return_value=tmp_path / "llama-server"),
        patch("services.local_ai_engine_service.subprocess.Popen", return_value=proc) as launch,
        patch("services.local_ai_engine_service.httpx.Client") as client,
        patch("services._local_ai_engine.llama_runtime_mixin._terminate_proc_tree") as terminate,
    ):
        client.return_value.__enter__.return_value.get.side_effect = stop_at_ready
        with pytest.raises(InterruptedError):
            eng.load_model(rec, cancel_event=cancelled)
        terminate.assert_called_with(proc)
        assert eng.loaded_model is None and eng._loading_proc is None
        with pytest.raises(InterruptedError):
            eng.load_model(rec, cancel_event=cancelled)
        assert launch.call_count == 1


def test_qwen4_onefile_does_not_override_embedded_ple_or_overcommit_vram(tmp_path: Path) -> None:
    from services.gguf_model_service import check_missing_gguf_shards
    from services._local_ai_engine.llama_runtime_mixin import _llama_device_summary

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService(cfg)
    main = tmp_path / "Qwen4-IQ2XXS-onefile.gguf"
    ple = tmp_path / "ple-Qwen4-Q4_0.gguf"
    mm = tmp_path / "mmproj-Qwen4-F16.gguf"
    files = [
        {"path": main.name, "size": 11_032_152_288},
        {"path": "Qwen4-Q2_K.gguf", "size": 13_154_842_432},
        {"path": ple.name, "size": 11_520_258_208},
    ]
    with patch.object(svc, "_list_remote_repo_files", return_value=("modelscope", files)):
        detail = svc.inspect_repo_variants("montherland/Qwen4_35B_A3B_GGUF")
    variants = {v["files"][0]["path"]: v for v in detail["variants"]}
    assert variants[main.name]["ple"] is None
    assert variants["Qwen4-Q2_K.gguf"]["ple"]["path"] == ple.name

    # 旧版安装记录和自动扫描都不应拿外置分片覆盖一体包，文件改名后同样适用。
    main = tmp_path / "renamed.gguf"
    main.write_bytes(_build_synthetic_gguf_bytes(
        [("general.architecture", "qwen4exp"), ("qwen4exp.context_length", 8192)],
        [("token_embd.weight", (64, 128)), ("per_layer_token_embd.weight", (64, 128))],
    ))
    mm.write_bytes(b"mmproj")
    assert not check_missing_gguf_shards(str(main), {"ple_path": str(ple)})
    ple.write_bytes(b"ple")
    rec = svc.import_local_gguf(main, mmproj_path=mm, capability="vision")
    assert not rec["ple_path"]
    rec["ple_path"] = str(ple)

    def launch_args() -> list[str]:
        with (
            patch("services._local_ai_engine.llama_runtime_mixin.sys", platform="win32"),
            patch.object(eng, "_resolve_engine_binary", return_value=tmp_path / "llama-server.exe"),
            patch("services.local_ai_engine_service.subprocess.Popen", side_effect=OSError("stop at launch")) as popen,
            pytest.raises(OSError, match="stop at launch"),
        ):
            eng.load_model(rec)
        return popen.call_args.args[0]

    with patch("services.gguf_model_service.detect_hardware_budget", return_value={"vram_gb": 12, "free_vram_gb": 2}):
        args = launch_args()
        assert "--ple" not in args and "-ot" not in args
        assert args[args.index("-np") + 1] == "1"
        assert args[args.index("-ngl") + 1] == "auto"
        assert "--no-mmproj-offload" in args and "--fit-target" in args
        eng.save_model_override(rec["id"], {"extra_args": "--parallel 2 --mmproj-offload -ub 64 --fit-target 1500"})
        args = launch_args()
        assert "-np" not in args and "--no-mmproj-offload" not in args
        assert args.count("-ub") == args.count("--fit-target") == 1

    discovered = "llama_prepare_model_devices: using device Vulkan0 (NVIDIA GeForce RTX 4070) - 9500 MiB free"
    assert _llama_device_summary([discovered]) == ""
    assert _llama_device_summary([discovered, "load_tensors: offloaded 0/41 layers to GPU"]) == "CPU 推理"
    summary = _llama_device_summary([discovered, "load_tensors: offloaded 32/41 layers to GPU"])
    assert "RTX 4070" in summary and "32/41" in summary
    assert summary in LocalAiView._format_ai_footer_metrics({"tps": 12, "llama_device_summary": summary})


def test_decoupled_ple_engram_pairing_and_root_error_extraction(tmp_path: Path) -> None:
    import pytest

    from services.gguf_model_service import GgufModelService, check_missing_gguf_shards
    from services.local_ai_engine_service import LocalAiEngineService, _extract_llama_root_error
    from views.ai.local_ai_view import LocalAiView

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService(cfg)

    # 1. 验证类似 montherland/Qwen4_35B_A3B_GGUF 的独立 ple-* 词表文件绝不作为独立 Q4_0 模型推荐，而是自动配对至主模型的 ple 槽位
    montherland_files = [
        {"path": "Qwen4-35B-A3.1B-Q2_K.gguf", "size": 13_154_842_432, "sha256": "main_q2"},
        {"path": "mmproj-Qwen4-35B-A3.1B-F16.gguf", "size": 899_283_616, "sha256": "mm_f16"},
        {"path": "ple-Qwen4-35B-A3.1B-Q4_0.gguf", "size": 11_520_258_208, "sha256": "ple_q4"},
    ]
    with patch.object(svc, "_list_remote_repo_files", return_value=("modelscope", montherland_files)):
        m_detail = svc.inspect_repo_variants("montherland/Qwen4_35B_A3B_GGUF")

    assert [v["quant"] for v in m_detail["variants"]] == ["Q2_K"]
    mv = m_detail["variants"][0]
    assert mv["ple"] is not None
    assert mv["ple"]["path"] == "ple-Qwen4-35B-A3.1B-Q4_0.gguf"
    assert mv["total_bytes"] == 13_154_842_432 + 899_283_616 + 11_520_258_208
    assert mv["resident_bytes"] == 13_154_842_432 + 899_283_616

    # 2. 验证类似 dealignai 的完整单文件一体包 (>= 19.5 GB) 不会强行重复绑定可选 engram/ 目录，同时过滤 mtp/dflash/imatrix
    dealign_files = [
        {"path": "Qwen4-35B-A3B-IQ2_XXS.gguf", "size": 22_410_000_000, "sha256": "all_in_one"},
        {"path": "engram/Qwen4-35B-A3B-engram-IQ4_NL.gguf", "size": 11_520_000_000, "sha256": "eng4"},
        {"path": "mtp-Qwen4-35B-A3B-Q8_0.gguf", "size": 2_030_000_000, "sha256": "mtp8"},
        {"path": "dflash2/Qwen4-35B-A3B-Dflash2-Q8_0.gguf", "size": 430_000_000, "sha256": "df8"},
        {"path": "Qwen4-35B-A3B-imatrix.gguf", "size": 390_000_000, "sha256": "im"},
    ]
    with patch.object(svc, "_list_remote_repo_files", return_value=("huggingface", dealign_files)):
        d_detail = svc.inspect_repo_variants("dealignai/Qwen4-35B-A3B-UNCENSORED-GGUF", source="huggingface")
    assert [v["quant"] for v in d_detail["variants"]] == ["IQ2_XXS"]
    assert d_detail["variants"][0]["ple"] is None

    # 3. 验证历史误把 ple-Qwen4-*.gguf 当主模型安装的记录能被立即识别为「缺少主权重」并阻止裸跑
    repo_dir = cfg.get_data_dir() / "models" / "gguf" / "montherland__Qwen4_35B_A3B_GGUF"
    repo_dir.mkdir(parents=True, exist_ok=True)
    ple_only = repo_dir / "ple-Qwen4-35B-A3.1B-Q4_0.gguf"
    ple_only.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "qwen4exp")],
            [("per_layer_token_embd.weight", (2048, 4096))],
        )
    )
    missing = check_missing_gguf_shards(str(ple_only))
    assert any("主模型权重" in s for s in missing)

    svc._save_installed_raw([
        {
            "id": "montherland/Qwen4_35B_A3B_GGUF:Q4_0",
            "title": "Qwen4_35B_A3B_GGUF (Q4_0)",
            "repo_id": "montherland/Qwen4_35B_A3B_GGUF",
            "source": "modelscope",
            "capability": "vision",
            "quant": "Q4_0",
            "model_path": str(ple_only),
            "shard_paths": [str(ple_only)],
            "size_bytes": ple_only.stat().st_size,
            "managed": True,
        }
    ])
    inst = svc.list_installed_models()
    assert any("主模型权重" in s for s in inst[0]["missing_shards"])
    with pytest.raises(RuntimeError, match="附属词表分片"):
        eng.load_model(inst[0])

    # 4. 验证 llama-server 标准错误流剥离退出包装噪音、精准保留根因报错
    sample_stderr = [
        "0.00.038.692 I srv    load_model: loading model '/tmp/ple-Qwen4-35B-A3.1B-Q4_0.gguf'",
        "0.00.038.976 E llama_model_load: error loading model: error loading model hyperparameters: key not found in model: qwen4exp.context_length",
        "0.00.038.978 E llama_model_load_from_file_impl: failed to load model",
        "0.00.039.023 E common_fit_params: encountered an error while trying to fit params to free device memory: failed to load model",
        "0.00.039.125 E llama_model_load: error loading model: error loading model hyperparameters: key not found in model: qwen4exp.context_length",
        "0.00.039.126 E cmn  common_init_: failed to load model '/tmp/ple-Qwen4-35B-A3.1B-Q4_0.gguf'",
        "0.00.039.127 E srv    load_model: failed to load model, '/tmp/ple-Qwen4-35B-A3.1B-Q4_0.gguf'",
        "0.00.039.130 I srv    operator(): operator(): cleaning up before exit...",
        "0.00.039.243 E srv  server_run_i: exiting due to model loading error",
    ]
    extracted = _extract_llama_root_error(sample_stderr)
    assert "qwen4exp.context_length" in extracted
    assert "cleaning up before exit" not in extracted

    page = _fake_page()
    view = LocalAiView(page, cfg)
    view._switch_to_mode("installed")
    assert _walk_layout_violations(view) == []


def test_download_progress_ticks_update_leaf_controls_without_rebuilding_buttons(tmp_path: Path) -> None:
    import flet as ft

    from services.gguf_model_service import GgufDownloadTask, GgufModelService
    from views.ai.local_ai_view import LocalAiView

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)

    m_dir = cfg.get_data_dir() / "models" / "gguf" / "demo"
    m_dir.mkdir(parents=True, exist_ok=True)
    m_path = m_dir / "demo-q4_k_m.gguf"
    m_path.write_bytes(b"DEMO")
    svc._save_installed_raw([
        {
            "id": "demo/model:Q4_K_M",
            "title": "demo (Q4_K_M)",
            "repo_id": "demo/model",
            "source": "modelscope",
            "capability": "chat",
            "quant": "Q4_K_M",
            "model_path": str(m_path),
            "shard_paths": [str(m_path)],
            "size_bytes": 1_000_000_000,
            "managed": True,
        }
    ])

    task = GgufDownloadTask(
        task_id="t1",
        model_id="Qwen/Qwen3.5-4B-GGUF:Q4_K_M",
        title="Qwen3.5-4B-GGUF (Q4_K_M)",
        state="downloading",
        progress=0.05,
        downloaded_bytes=150_000_000,
        total_bytes=3_000_000_000,
        speed_mbps=12.5,
        repo_id="Qwen/Qwen3.5-4B-GGUF",
        quant="Q4_K_M",
        source="modelscope",
        capability="chat",
    )
    svc.tasks[task.model_id] = task

    page = _fake_page()
    view = LocalAiView(page, cfg)
    view._switch_to_mode("installed")
    initial_card_ids = [id(c) for c in view.installed_list_col.controls]
    assert len(initial_card_ids) >= 3

    full_updates = 0
    leaf_batches: list[list[ft.Control]] = []
    orig_safe_update = view._safe_update
    orig_safe_many = view._safe_update_many

    def _spy_full(ctrl=None):
        nonlocal full_updates
        full_updates += 1
        return orig_safe_update(ctrl)

    def _spy_many(ctrls):
        leaf_batches.append(list(ctrls))
        return orig_safe_many(ctrls)

    view._safe_update = _spy_full  # type: ignore[method-assign]
    view._safe_update_many = _spy_many  # type: ignore[method-assign]

    # 连续触发 15 次下载进度跳动：绝不允许整页 _safe_update 或替换任何按钮/卡片实例
    for step in range(1, 16):
        task.progress = round(0.05 + step * 0.05, 3)
        task.downloaded_bytes = int(3_000_000_000 * task.progress)
        task.speed_mbps = round(10.0 + step * 0.5, 1)
        view._on_global_download_task_update(task)

    assert full_updates == 0
    assert [id(c) for c in view.installed_list_col.controls] == initial_card_ids
    assert len(leaf_batches) == 15
    for batch in leaf_batches:
        assert all(isinstance(c, (ft.Text, ft.ProgressBar)) for c in batch)

    ref = view._installed_dl_refs[task.model_id]
    assert "80%" in ref["pill_txt"].value
    assert ref["bar"].value == 0.8
    assert "80%" in view._top_dl_txt.value

    # 当状态发生真实结构迁移（downloading -> paused）时，执行一次卡片结构刷新切换为「继续下载」按钮
    task.state = "paused"
    view._on_global_download_task_update(task)
    assert full_updates == 1
    assert _walk_layout_violations(view) == []


def test_market_and_installed_size_fit_and_edition_consistency(tmp_path: Path) -> None:
    import flet as ft

    from services.gguf_model_service import GgufModelService, evaluate_model_fit_detail
    from views.ai.local_ai_view import LocalAiView

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)
    hw_24g = {
        "ram_gb": 24.0,
        "vram_gb": 16.8,
        "gpu_name": "Apple 芯片统一内存",
        "device_summary": "Apple 芯片 · 24 GB 统一内存",
        "fast_budget_gb": 16.8,
        "hybrid_budget_gb": 18.7,
        "recommend_max_file_gb": 13.9,
    }

    # 1. 验证 19.6 GB > 18.7 GB 安全上限（但 < 24 GB 物理内存）时的文案自洽，绝不再出现「需 19.6 GB，超出本机容量 24 GB」
    err_fit = evaluate_model_fit_detail(int(16.3 * (1024 ** 3)), hw_24g)
    assert err_fit["tone"] == "error"
    assert "18.7 GB" in err_fit["reason"]
    assert "总内存 24 GB" in err_fit["reason"]

    # 2. 验证带共享 ngram/PLE 词表的 4 档版本体积严格递增、标题与描述绝不倒挂，且左右两侧卡片流畅度标签 100% 一致
    gsq_files = [
        {"path": "Qwen4-GSQ-IQ2_S-00001-of-00002.gguf", "size": int(12.43 * (1024 ** 3)), "sha256": "a"},
        {"path": "Qwen4-GSQ-IQ2_M-00001-of-00002.gguf", "size": int(13.44 * (1024 ** 3)), "sha256": "b"},
        {"path": "Qwen4-GSQ-IQ3_XXS-00001-of-00002.gguf", "size": int(14.44 * (1024 ** 3)), "sha256": "c"},
        {"path": "Qwen4-GSQ-IQ3_S-00001-of-00002.gguf", "size": int(15.44 * (1024 ** 3)), "sha256": "d"},
        {"path": "mmproj-F16.gguf", "size": int(0.84 * (1024 ** 3)), "sha256": "m"},
        {"path": "ngram/Qwen4-ngram-Q8_0.gguf", "size": int(20.30 * (1024 ** 3)), "sha256": "n"},
    ]
    strata_aux_only = [
        {"path": "Qwen4-35B-A3B-PLE-Q4.gguf", "size": int(10.73 * (1024 ** 3)), "sha256": "p"},
    ]
    with patch.object(svc, "hardware_info", return_value=hw_24g):
        with patch.object(svc, "_list_remote_repo_files", return_value=("modelscope", gsq_files)):
            gsq_detail = svc.inspect_repo_variants("ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF")
        with patch.object(svc, "_list_remote_repo_files", return_value=("huggingface", strata_aux_only)):
            strata_detail = svc.inspect_repo_variants("strata-engine/Qwen4-35B-A3B-Strata", source="huggingface")

        assert strata_detail["variants"] == []
        vs = gsq_detail["variants"]
        assert [v["quant"] for v in vs] == ["IQ2_S", "IQ2_M", "IQ3_XXS", "IQ3_S"]
        assert [v["total_bytes"] for v in vs] == sorted(v["total_bytes"] for v in vs)
        assert vs[0]["fit_label"] == "本机流畅"

        # 安装带独立 ple_path 的完整模型，验证「我的模型」同样识别为「本机流畅」而非按 24GB 总文件误判「带不动」
        m_dir = cfg.get_data_dir() / "models" / "gguf" / "montherland"
        m_dir.mkdir(parents=True, exist_ok=True)
        main_p = m_dir / "Qwen4-Q2_K.gguf"
        ple_p = m_dir / "ple-Qwen4-Q4_0.gguf"
        main_p.write_bytes(b"M" * 64)
        ple_p.write_bytes(b"P" * 64)
        with patch.object(Path, "stat") as orig_stat:
            pass  # 使用真实文件配合合理 size_bytes 验证辅助拆分函数
        from views.ai.local_ai_view import _split_installed_resident_and_mmap_bytes

        rec_sample = {
            "id": "montherland/Qwen4:Q2_K",
            "title": "Qwen4 (Q2_K)",
            "repo_id": "montherland/Qwen4",
            "capability": "vision",
            "quant": "Q2_K",
            "model_path": str(main_p),
            "ple_path": str(ple_p),
            "size_bytes": 128,
        }
        res_b, mmap_b = _split_installed_resident_and_mmap_bytes(rec_sample)
        assert res_b == 64 and mmap_b == 64

        page = _fake_page()
        view = LocalAiView(page, cfg)
        view._market_repos = [
            {
                "repo_id": "ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF",
                "source": "modelscope",
                "title": "Qwen4-35B-A3B-GSQ-RCO",
                "capability": "vision",
                "summary": "test",
            },
            {
                "repo_id": "strata-engine/Qwen4-35B-A3B-Strata",
                "source": "huggingface",
                "title": "Qwen4-35B-A3B-Strata",
                "capability": "chat",
                "summary": "aux only",
            },
        ]
        view._selected_repo = view._market_repos[0]
        view._inspected_repo_data = gsq_detail
        view._render_variant_details()
        view._render_market_repo_list()

        def _collect_texts(ctrl) -> list[str]:
            out: list[str] = []
            if isinstance(ctrl, ft.Text) and ctrl.value:
                out.append(str(ctrl.value))
            c = getattr(ctrl, "content", None)
            if c is not None:
                out.extend(_collect_texts(c))
            for ch in getattr(ctrl, "controls", None) or []:
                out.extend(_collect_texts(ch))
            return out

        left_card_0_texts = " | ".join(_collect_texts(view.repo_list_col.controls[0]))
        left_card_1_texts = " | ".join(_collect_texts(view.repo_list_col.controls[1]))
        right_card_0_texts = " | ".join(_collect_texts(view.variant_detail_col.controls[2]))
        right_card_1_texts = " | ".join(_collect_texts(view.variant_detail_col.controls[3]))
        right_card_2_texts = " | ".join(_collect_texts(view.variant_detail_col.controls[4]))

        # 左右两侧首推流畅度与体积完全一致
        assert "本机流畅" in left_card_0_texts and "带不动" not in left_card_0_texts
        assert "常驻 13.27 GB · 下载 33.57 GB" in left_card_0_texts
        assert "本机流畅" in right_card_0_texts and "常驻权重 13.27 GB + 磁盘按需词表 20.30 GB" in right_card_0_texts
        assert "超轻省内存版" in right_card_0_texts

        # 后续体积更大的版本绝不倒挂声称「占用内存更少」或「极限压缩体积」
        assert "占用内存更少" not in right_card_1_texts and "极限压缩体积" not in right_card_1_texts
        assert "占用内存更少" not in right_card_2_texts and "极限压缩体积" not in right_card_2_texts

        # 仅含附属 PLE 词表的残缺仓库明确显示「不可独立运行」，绝不误标「本机流畅」
        assert "不可独立运行" in left_card_1_texts and "本机流畅" not in left_card_1_texts
        assert _walk_layout_violations(view) == []


def test_output_tokens_custom_media_resolutions_and_malformed_tool_json_guard(tmp_path: Path) -> None:
    import json

    from services.gguf_model_service import GgufModelService
    from services.local_ai_agent_harness import LocalAgentHarness
    from services.local_ai_engine_service import (
        LocalAiEngineService,
        format_max_tokens_label,
        parse_max_tokens_input,
    )
    from views.ai.local_ai_view import LocalAiView

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService(cfg)
    harness = LocalAgentHarness(eng, cfg)

    # 1. 验证 Output Tokens 解析与格式化
    assert parse_max_tokens_input("8k") == 8192
    assert parse_max_tokens_input("6000") == 6000
    assert parse_max_tokens_input("0") == 0
    assert parse_max_tokens_input("auto") == 0
    assert format_max_tokens_label(4096) == "4K"
    assert format_max_tokens_label(0) == "自动"

    # 2. 验证低比特模型生成未闭合引号的半截 tool_calls JSON 时，Agent 循环自动修复合法化，绝不抛 Unterminated string
    seen_round_msgs: list[list[dict]] = []
    seen_max_toks: list[int] = []

    def _fake_stream(messages, **kwargs):
        seen_round_msgs.append([dict(m) for m in messages])
        seen_max_toks.append(int(kwargs.get("max_tokens", 0)))
        if len(seen_round_msgs) == 1:
            return {
                "thinking": "",
                "answer": "",
                "tool_calls": [
                    {
                        "id": "call_broken_1",
                        "type": "function",
                        "function": {
                            "name": "mtools_search",
                            "arguments": '{"query": "compress image without closing quote and broken tail...',
                        },
                    }
                ],
                "svg_code": "",
                "ttft_ms": 10.0,
                "tps": 20.0,
                "tokens": 25,
            }
        return {
            "thinking": "",
            "answer": "已完成检索并正常回复。",
            "tool_calls": [],
            "svg_code": "",
            "ttft_ms": 10.0,
            "tps": 20.0,
            "tokens": 12,
        }

    with patch.object(eng, "stream_chat_completion", side_effect=_fake_stream):
        turn_res = harness.run_turn(
            [{"role": "user", "content": "测试半截 JSON"}],
            session_id="s_json_guard",
            max_tokens=8192,
        )
    assert turn_res["answer"] == "已完成检索并正常回复。"
    assert seen_max_toks == [8192, 8192]
    round2_assistant_msg = next(m for m in seen_round_msgs[1] if m.get("role") == "assistant" and m.get("tool_calls"))
    # 写回上下文的 arguments 必须是合法 JSON 字符串，不再携带未闭合双引号
    assert json.loads(round2_assistant_msg["tool_calls"][0]["function"]["arguments"]) == {}

    # 3. 验证对话栏 Output Tokens 快捷胶囊 + 生图/生视频分辨率与自定义宽高/步数控件
    m_dir = cfg.get_data_dir() / "models" / "gguf" / "media"
    m_dir.mkdir(parents=True, exist_ok=True)
    p_chat = m_dir / "chat.gguf"
    p_img = m_dir / "img.gguf"
    p_vid = m_dir / "vid.gguf"
    for p in (p_chat, p_img, p_vid):
        p.write_bytes(b"TEST")
    svc._save_installed_raw([
        {"id": "t/chat:Q4", "title": "chat", "repo_id": "t/chat", "capability": "chat", "quant": "Q4", "model_path": str(p_chat), "size_bytes": 100, "managed": True},
        {"id": "t/img:Q4", "title": "img", "repo_id": "t/img", "capability": "image_gen", "quant": "Q4", "model_path": str(p_img), "size_bytes": 100, "managed": True},
        {"id": "t/vid:Q4", "title": "vid", "repo_id": "t/vid", "capability": "video_gen", "quant": "Q4", "model_path": str(p_vid), "size_bytes": 100, "managed": True},
    ])

    page = _fake_page()
    view = LocalAiView(page, cfg)
    assert view.max_tokens_menu.visible is True
    assert view._max_tokens_label.value == "输出 4K"

    view._on_quick_select_max_tokens(16384)
    assert view._max_tokens_label.value == "输出 ≤8K"
    assert "16K" in view.max_tokens_menu.tooltip
    assert eng.get_launch_params()["max_tokens"] == 16384
    assert view.param_max_tokens_dropdown.value == "16384"

    view._on_quick_select_max_tokens(0)
    assert view._max_tokens_label.value == "输出 自动"
    assert eng.get_launch_params()["max_tokens"] == 0

    # 切换到图片生成模型：测试标准分辨率列表与自定义宽高/步数展开
    view._selected_model_id = "t/img:Q4"
    view._sync_composer_for_capability()
    assert view.image_gen_bar.visible is True
    assert view.max_tokens_menu.visible is False
    assert any(o.key == "1280x720" for o in view.aspect_dropdown.options)
    view.aspect_dropdown.value = "custom"
    view._on_img_resolution_change()
    assert view.img_custom_w_tf.visible is True and view.img_custom_h_tf.visible is True
    view.steps_dropdown.value = "custom"
    view._on_img_steps_change()
    assert view.img_custom_steps_tf.visible is True
    assert _walk_layout_violations(view) == []

    # 切换到视频生成模型：测试视频分辨率列表与自定义宽高展开
    view._selected_model_id = "t/vid:Q4"
    view._sync_composer_for_capability()
    assert view.video_gen_bar.visible is True
    assert any(o.key == "1280x720" for o in view.video_aspect_dropdown.options)
    view.video_aspect_dropdown.value = "custom"
    view._on_vid_resolution_change()
    assert view.vid_custom_w_tf.visible is True and view.vid_custom_h_tf.visible is True
    assert _walk_layout_violations(view) == []


def test_audio_tts_and_music_custom_specs_and_postprocess(tmp_path):
    """验证语音生成与音乐创作支持显式/自定义采样率、导出格式、保调语速与音乐时长步长换算。"""
    import array
    import sys
    import wave
    from unittest.mock import patch

    from services.gguf_model_service import GgufModelService
    from services.local_ai_engine_service import LocalAiEngineService
    from views.ai.local_ai_view import LocalAiView

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService(cfg.get_data_dir())
    eng = LocalAiEngineService(cfg)

    # 1. 验证 atempo 滤镜链与无 FFmpeg 时的标准库 WAV 重采样/声道转换兜底
    assert eng._build_atempo_filter(1.25) == "atempo=1.2500"
    assert eng._build_atempo_filter(2.5) == "atempo=2.0,atempo=1.2500"
    assert eng._build_atempo_filter(0.4) == "atempo=0.5,atempo=0.8000"

    src_wav = tmp_path / "raw_24k_mono.wav"
    dst_wav = tmp_path / "out_48k_stereo.wav"
    pcm = array.array("h", [int((i % 200 - 100) * 120) for i in range(2400)])
    with wave.open(str(src_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(pcm.tobytes())

    out_sr, out_ch, out_dur = eng._resample_wav_stdlib(
        src_wav,
        dst_wav,
        target_sr=48000,
        target_channels=2,
    )
    assert out_sr == 48000
    assert out_ch == 2
    assert abs(out_dur - 0.1) < 0.02
    with wave.open(str(dst_wav), "rb") as wf_check:
        assert wf_check.getframerate() == 48000
        assert wf_check.getnchannels() == 2

    # 2. 验证音乐生成按自定义秒数换算 -n codec tokens (30s -> 1500 tokens) + 采样率转换
    bin_dir = tmp_path / "fake_llama_bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    llama_srv = bin_dir / ("llama-server.exe" if sys.platform == "win32" else "llama-server")
    llama_tts = bin_dir / ("llama-tts.exe" if sys.platform == "win32" else "llama-tts")
    llama_srv.write_bytes(b"FAKE")
    llama_tts.write_bytes(b"FAKE")

    m_dir = cfg.get_data_dir() / "models" / "gguf" / "audio"
    m_dir.mkdir(parents=True, exist_ok=True)
    p_tts = m_dir / "tts.gguf"
    p_music = m_dir / "music.gguf"
    p_tts.write_bytes(b"FAKE_GGUF")
    p_music.write_bytes(b"FAKE_GGUF")

    captured_cmds: list[list[str]] = []

    class _FakeTtsProc:
        def __init__(self, cmd):
            captured_cmds.append(list(cmd))
            out_idx = cmd.index("--output") + 1
            out_file = Path(cmd[out_idx])
            shutil.copy2(src_wav, out_file)
            self.stdin = None
            self.stdout = io.BytesIO(b"tts ok\n")
            self.stderr = None
            self.pid = 999991

        def wait(self, timeout=None):
            return 0

        def poll(self):
            return 0

    import io
    import shutil
    from pathlib import Path

    music_rec = {
        "id": "t/music:Q4",
        "title": "YuE2-Music",
        "repo_id": "t/music",
        "capability": "music_gen",
        "quant": "Q4",
        "model_path": str(p_music),
        "size_bytes": 100,
        "managed": True,
    }
    with (
        patch.object(eng, "_resolve_engine_binary", return_value=llama_srv),
        patch.object(eng, "_resolve_ffmpeg_tools", return_value=(None, None)),
        patch("services.local_ai_engine_service.subprocess.Popen", side_effect=lambda cmd, **kw: _FakeTtsProc(cmd)),
    ):
        res_music = eng.generate_audio(
            music_rec,
            "[verse] hello world",
            duration_seconds=30.0,
            target_sample_rate=44100,
            channels=2,
            audio_format="wav",
        )
    assert len(captured_cmds) >= 1
    cmd0 = captured_cmds[0]
    n_idx = cmd0.index("-n") + 1
    assert cmd0[n_idx] == "1500"
    assert res_music["sample_rate"] == 44100
    assert res_music["channels"] == 2
    assert res_music["format"] == "wav"

    # 3. 验证前端 TTS / Music 工具栏控件、内嵌音色提示与零布局冲突
    svc._save_installed_raw([
        {
            "id": "t/tts:Q4",
            "title": "Kokoro-TTS",
            "repo_id": "t/tts",
            "capability": "tts",
            "quant": "Q4",
            "model_path": str(p_tts),
            "size_bytes": 100,
            "managed": True,
            "gguf_meta": {"embedded_voices": ["af_heart", "zf_xiaobei"]},
        },
        music_rec,
    ])
    page = _fake_page()
    view = LocalAiView(page, cfg)
    view._selected_model_id = "t/tts:Q4"
    view._sync_composer_for_capability()
    assert view.tts_bar.visible is True
    assert view.music_bar.visible is False
    assert "af_heart" in (view.tts_voice_tf.hint_text or "")
    assert {o.key for o in view.tts_format_dropdown.options} >= {"wav", "mp3", "flac", "m4a"}
    view.tts_sr_dropdown.value = "custom"
    view._on_tts_sr_change()
    assert view.tts_custom_sr_tf.visible is True
    view.tts_speed_dropdown.value = "custom"
    view._on_tts_speed_change()
    assert view.tts_custom_speed_tf.visible is True
    assert _walk_layout_violations(view) == []

    view._selected_model_id = "t/music:Q4"
    view._sync_composer_for_capability()
    assert view.music_bar.visible is True
    assert view.tts_bar.visible is False
    assert {o.key for o in view.music_format_dropdown.options} >= {"wav", "mp3", "flac", "m4a"}
    view.music_dur_dropdown.value = "custom"
    view._on_music_dur_change()
    assert view.music_custom_dur_tf.visible is True
    view.music_sr_dropdown.value = "custom"
    view._on_music_sr_change()
    assert view.music_custom_sr_tf.visible is True
    assert _walk_layout_violations(view) == []


def test_api_gateway_custom_params_docs_and_model_introspection(tmp_path):
    """验证开放 API 网关全量自定义参数透传、/docs 离线文档、/v1/models/{id} 按模型参数内省与应用内弹窗。"""
    import base64
    from unittest.mock import patch
    from urllib.parse import quote
    import httpx

    from services.gguf_model_service import GgufModelService
    from services.local_ai_api_server import LocalAiApiServer
    from services.local_ai_engine_service import LocalAiEngineService
    from views.ai.local_ai_view import LocalAiView

    cfg = _TempConfig(tmp_path)
    gguf_svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService.instance(cfg)
    srv = LocalAiApiServer(cfg)

    m_dir = cfg.get_data_dir() / "models" / "gguf" / "api_test"
    m_dir.mkdir(parents=True, exist_ok=True)
    f_flux = m_dir / "flux-dev.gguf"
    f_tts = m_dir / "kokoro-tts.gguf"
    f_music = m_dir / "yue2-music.gguf"
    for fp in (f_flux, f_tts, f_music):
        fp.write_bytes(b"FAKE")

    gguf_svc._save_installed_raw([
        {
            "id": "demo/flux-dev:Q4_K_M",
            "title": "Flux-Dev",
            "repo_id": "demo/flux-dev",
            "capability": "image_gen",
            "quant": "Q4_K_M",
            "model_path": str(f_flux),
            "size_bytes": 1024,
            "managed": True,
            "gguf_meta": {"architecture": "flux", "has_guidance_embed": True},
        },
        {
            "id": "demo/kokoro-tts:Q8_0",
            "title": "Kokoro-TTS",
            "repo_id": "demo/kokoro-tts",
            "capability": "tts",
            "quant": "Q8_0",
            "model_path": str(f_tts),
            "size_bytes": 1024,
            "managed": True,
            "gguf_meta": {"embedded_voices": ["af_heart", "zf_xiaobei"], "languages": ["zh", "en"]},
        },
        {
            "id": "demo/yue2:Q4_K_M",
            "title": "YuE2-3B",
            "repo_id": "demo/yue2",
            "capability": "music_gen",
            "quant": "Q4_K_M",
            "model_path": str(f_music),
            "size_bytes": 1024,
            "managed": True,
            "gguf_meta": {"context_length": 24576},
        },
    ])

    base_v1 = srv.start(port=0)
    gateway_root = base_v1[:-3]
    api_key = srv.get_config()["api_key"]
    assert api_key, "网关默认启动应自动生成随机 API Key"
    auth_headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(timeout=10.0, headers=auth_headers) as client:
            # 1. /docs 与 /openapi.json 可离线访问且内嵌全部已装模型（不含明文 Key）
            r_docs = client.get(f"{gateway_root}/docs")
            assert r_docs.status_code == 200
            assert "Flux-Dev" in r_docs.text and "Kokoro-TTS" in r_docs.text and "YuE2-3B" in r_docs.text
            assert api_key not in r_docs.text

            r_oa = client.get(f"{gateway_root}/openapi.json")
            assert r_oa.status_code == 200
            assert "demo/flux-dev:Q4_K_M" in r_oa.json()["x-installed-models"]

            # 未携带 Bearer Token 的 API 请求应被拒绝 (401)
            enc_flux = quote("demo/flux-dev:Q4_K_M", safe="")
            with httpx.Client(timeout=10.0) as anon_client:
                assert anon_client.get(f"{base_v1}/models/{enc_flux}").status_code == 401

            # 2. /v1/models/{id} 与 /api/show 按模型动态返回专属参数与 GGUF 特征
            r_flux_spec = client.get(f"{base_v1}/models/{enc_flux}")
            assert r_flux_spec.status_code == 200
            flux_spec = r_flux_spec.json()
            assert flux_spec["endpoint"] == "/v1/images/generations"
            param_names = {p["name"] for p in flux_spec["supported_parameters"]}
            assert {"width / height", "steps", "cfg_scale", "sampling_method", "negative_prompt", "init_image", "strength"} <= param_names
            cfg_param = next(p for p in flux_spec["supported_parameters"] if p["name"] == "cfg_scale")
            assert "1.0" in str(cfg_param["default"])

            r_show_tts = client.post(f"{gateway_root}/api/show", json={"model": "Kokoro-TTS"})
            assert r_show_tts.status_code == 200
            tts_spec = r_show_tts.json()
            voice_param = next(p for p in tts_spec["supported_parameters"] if p["name"] == "voice")
            assert "af_heart" in str(voice_param["range"])

            # 3. 验证生图接口完整透传自定义宽高、CFG、采样器、负向提示词、种子与 Base64 init_image
            fake_out_img = tmp_path / "gen_out.png"
            fake_out_img.write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG")
            seen_img_kwargs: dict = {}

            def _spy_gen_img(rec, prompt, **kw):
                seen_img_kwargs.update(kw)
                seen_img_kwargs["init_exists"] = bool(kw.get("init_image") and kw["init_image"].is_file())
                return {"image_path": str(fake_out_img), "width": kw["width"], "height": kw["height"], "steps": kw["steps"], "seed": 12345}

            tiny_b64 = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nTINY").decode("ascii")
            with patch.object(eng, "generate_image", side_effect=_spy_gen_img):
                r_ig = client.post(
                    f"{base_v1}/images/generations",
                    json={
                        "model": "Flux-Dev",
                        "prompt": "cyberpunk alley",
                        "negative_prompt": "blurry",
                        "width": 1344,
                        "height": 768,
                        "steps": 24,
                        "cfg_scale": 1.2,
                        "sampling_method": "heun",
                        "seed": 12345,
                        "init_image": tiny_b64,
                        "strength": 0.55,
                        "response_format": "path",
                    },
                )
            assert r_ig.status_code == 200
            assert seen_img_kwargs["width"] == 1344 and seen_img_kwargs["height"] == 768
            assert seen_img_kwargs["steps"] == 24 and abs(seen_img_kwargs["cfg_scale"] - 1.2) < 1e-6
            assert seen_img_kwargs["negative_prompt"] == "blurry"
            assert seen_img_kwargs["sampling_method"] == "heun"
            assert seen_img_kwargs["seed"] == 12345
            assert seen_img_kwargs["init_exists"] is True
            assert abs(seen_img_kwargs["strength"] - 0.55) < 1e-6

            # 4. 验证音乐/语音接口完整透传采样率、格式、时长、声道、语速与温度
            fake_flac = tmp_path / "song.flac"
            fake_flac.write_bytes(b"fLaC_FAKE_AUDIO")
            seen_aud_kwargs: dict = {}

            def _spy_gen_aud(rec, prompt, **kw):
                seen_aud_kwargs.update(kw)
                return {
                    "audio_path": str(fake_flac),
                    "duration_s": 45.0,
                    "sample_rate": 48000,
                    "channels": 2,
                    "format": "flac",
                    "speed": 1.0,
                    "cloned": False,
                    "elapsed_s": 1.2,
                }

            with patch.object(eng, "generate_audio", side_effect=_spy_gen_aud):
                r_aud = client.post(
                    f"{base_v1}/audio/music",
                    json={
                        "model": "YuE2-3B",
                        "prompt": "[verse] night sky",
                        "music_tags": "ambient piano",
                        "duration": 45,
                        "sample_rate": 48000,
                        "channels": 2,
                        "response_format": "flac",
                        "temperature": 0.85,
                        "seed": 77,
                    },
                )
            assert r_aud.status_code == 200
            assert r_aud.headers.get("content-type") == "audio/flac"
            assert r_aud.headers.get("x-sample-rate") == "48000"
            assert seen_aud_kwargs["duration_seconds"] == 45.0
            assert seen_aud_kwargs["target_sample_rate"] == 48000
            assert seen_aud_kwargs["channels"] == 2
            assert seen_aud_kwargs["audio_format"] == "flac"
            assert abs(seen_aud_kwargs["temperature"] - 0.85) < 1e-6
            assert seen_aud_kwargs["seed"] == 77
    finally:
        srv.stop()

    # 5. 验证应用内「API 文档与模型参数」弹窗与整视图无任何 Flutter 布局冲突
    shown_dialogs = []
    page = _fake_page()
    page.show_dialog = lambda d: shown_dialogs.append(d)
    view = LocalAiView(page, cfg)
    view._render_installed_list()
    assert _walk_layout_violations(view) == []
    view._open_api_docs_dialog(model_id="demo/flux-dev:Q4_K_M")
    assert len(shown_dialogs) == 1
    assert _walk_layout_violations(shown_dialogs[0].content) == []


def test_standalone_dit_flux3_companion_pairing_and_sd_log_buffering(tmp_path):
    """验证 unsloth/flux-3-image-klein-GGUF 等独立 DiT 自动配对跨仓 VAE/编码器、生图不误退 -m 且日志无半截重复。"""
    import io
    import sys
    from unittest.mock import patch

    from services.gguf_model_service import GgufModelService, resolve_external_diffusion_companions
    from services.local_ai_engine_service import LocalAiEngineService, _extract_sd_root_error

    # 1. 跨仓共享组件解析准确命中 Flux.3 (Qwen3-VL-4B-Instruct + Flux2 VAE)
    comp = resolve_external_diffusion_companions("unsloth/flux-3-image-klein-GGUF", "flux-3-image-klein-Q4_K_M.gguf")
    assert comp["te_kind"] == "llm"
    assert "Qwen3VL-4B-Instruct" in comp["te"]["path"]
    assert "flux2-vae.safetensors" in comp["vae"]["path"]
    assert "mmproj-Qwen3VL-4B-Instruct" in comp["llm_vision"]["path"]

    cfg = _TempConfig(tmp_path)
    gguf_svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService(cfg)

    # 2. 已安装独立 DiT 模型在 _shared_aux 已有或下载完成后自动绑定持久化 vae_path / te_path
    dit_dir = gguf_svc.models_root / "unsloth__flux-3-image-klein-GGUF"
    dit_dir.mkdir(parents=True, exist_ok=True)
    dit_file = dit_dir / "flux-3-image-klein-Q4_K_M.gguf"
    dit_file.write_bytes(b"FAKE_DIT")

    shared_dir = gguf_svc.models_root / "_shared_aux"
    shared_dir.mkdir(parents=True, exist_ok=True)
    fake_vae = shared_dir / "flux2-vae.safetensors"
    fake_te = shared_dir / "Qwen3VL-4B-Instruct-Q4_K_M.gguf"
    fake_vis = shared_dir / "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf"
    fake_vae.write_bytes(b"V" * 2048)
    fake_te.write_bytes(b"T" * 2048)
    fake_vis.write_bytes(b"M" * 2048)

    rec = {
        "id": "unsloth/flux-3-image-klein-GGUF:Q4_K_M",
        "title": "flux-3-image-klein-GGUF (Q4_K_M)",
        "repo_id": "unsloth/flux-3-image-klein-GGUF",
        "capability": "image_gen",
        "quant": "Q4_K_M",
        "model_path": str(dit_file),
        "vae_path": "",
        "te_path": "",
        "te_kind": "",
        "gguf_meta": {"architecture": "flux", "diffusion_layout": "standalone_dit"},
        "size_bytes": 2048,
        "managed": True,
    }
    gguf_svc._save_installed_raw([rec])

    patched_comp = {
        "vae": {**comp["vae"], "size": 2048},
        "te": {**comp["te"], "size": 2048},
        "llm_vision": {**comp["llm_vision"], "size": 2048},
        "te_kind": "llm",
    }
    ref_img = tmp_path / "ref.png"
    ref_img.write_bytes(b"PNG")

    sd_bin = tmp_path / ("sd-cli.exe" if sys.platform == "win32" else "sd-cli")
    sd_bin.write_bytes(b"FAKE_SD")

    captured_cmds: list[list[str]] = []

    class _FakeFailingSdProc:
        def __init__(self, cmd):
            captured_cmds.append(list(cmd))
            long_log = (
                "[I] Detected model family: Flux.3 Image Klein\n"
                "[E] simulated out of memory during high-res decode at 2560x2560 resolution\n"
                "[I] ggml: ggml_metal_free: deallocating\n"
            ).encode("utf-8")
            self.stdin = None
            self.stdout = io.BytesIO(long_log)
            self.stderr = None
            self.pid = 999992

        def wait(self, timeout=None):
            return 1

        def poll(self):
            return 1

    with (
        patch("services.gguf_model_service.resolve_external_diffusion_companions", return_value=patched_comp),
        patch.object(eng, "_resolve_engine_binary", return_value=sd_bin),
        # 固定硬件条件，显存不足时允许一次分层卸载重试。
        patch.object(eng, "_resolve_sd_vram_offload_plan", return_value=([], True)),
        patch("services.local_ai_engine_service.subprocess.Popen", side_effect=lambda cmd, **kw: _FakeFailingSdProc(cmd)),
    ):
        try:
            eng.generate_image(rec, "hand-drawn seaside station", width=1344, height=768, steps=16, init_image=ref_img)
            assert False, "expected RuntimeError"
        except RuntimeError as exc:
            msg = str(exc)
            # 验证长行不会被 64/128 字节切碎成多段半截重复，且剔除了 ggml_metal_free 噪音
            assert msg.count("simulated out of memory") == 1
            assert "ggml_metal_free" not in msg

    # standalone_dit 重试时也必须使用 --diffusion-model，不能回退到 -m。
    assert len(captured_cmds) == 2
    assert "--offload-to-cpu" not in captured_cmds[0] and "--offload-to-cpu" in captured_cmds[1]
    assert "--diffusion-model" in captured_cmds[1] and "-m" not in captured_cmds[1]
    cmd0 = captured_cmds[0]
    assert "--diffusion-model" in cmd0 and "-m" not in cmd0
    assert "--vae" in cmd0 and str(fake_vae) in cmd0
    assert "--llm" in cmd0 and str(fake_te) in cmd0
    assert "--llm_vision" in cmd0 and str(fake_vis) in cmd0
    assert "-r" in cmd0 and str(ref_img) in cmd0

    saved_rec = gguf_svc.get_installed_model("unsloth/flux-3-image-klein-GGUF:Q4_K_M")
    assert saved_rec is not None
    assert saved_rec["vae_path"] == str(fake_vae)
    assert saved_rec["te_path"] == str(fake_te)
    assert _extract_sd_root_error(["[E] first err", "[I] ggml: ggml_metal_free: deallocating"]) == "[E] first err"


def test_visual_workflow_pipeline_folder_watcher_and_mcp_local_ai(tmp_path):
    """验证可视化工具流水线（零裸 JSON）、目录监控真实落盘触发与 mtools_local_ai MCP 参数自省/音频调用。"""
    import json
    from unittest.mock import patch
    from PIL import Image

    import mcp_server.app  # noqa: F401
    from mcp_server.handlers import call_handler
    from mcp_server.runtime import init_runtime
    from services.gguf_model_service import GgufModelService
    from services.local_ai_engine_service import LocalAiEngineService
    from services.platform_productivity_service import FolderWatcherService
    from services.workflow_service import (
        WorkflowService,
        describe_workflow_steps,
        get_pipeline_tool_catalog,
        get_tool_param_form_specs,
    )
    from views.others.folder_watcher_view import FolderWatcherView
    from views.others.workflow_view import WorkflowView

    cfg = _TempConfig(tmp_path)
    init_runtime(cfg)

    # 1. 可视化工具目录与表单参数生成（自动剔除 input_path / output_path，中文友好标签）
    catalog = get_pipeline_tool_catalog()
    assert len(catalog) >= 35
    cat_ids = {c["tool_id"] for c in catalog}
    assert {"image.compress", "image.resize", "image.format", "video.compress", "audio.format", "others.pdf_tool"} <= cat_ids
    assert "others.workflow" not in cat_ids

    fmt_specs = get_tool_param_form_specs("image.format")
    spec_names = [s["name"] for s in fmt_specs]
    assert "input_path" not in spec_names and "output_path" not in spec_names
    tf_spec = next(s for s in fmt_specs if s["name"] == "target_format")
    assert tf_spec["control"] == "select" and any(k == "webp" for k, _ in tf_spec["options"])

    # 2. WorkflowView 与 FolderWatcherView 全可视化交互与零 Flutter 布局违规
    shown_dialogs = []
    page = _fake_page()
    page.show_dialog = lambda d: shown_dialogs.append(d)

    wf_view = WorkflowView(page, cfg)
    assert not hasattr(wf_view, "steps_json_field")
    assert len(wf_view.steps) == 3
    assert "去除" in describe_workflow_steps(wf_view.steps) or "EXIF" in describe_workflow_steps(wf_view.steps)

    wf_view.builder.add_or_replace_tool("image.watermark")
    assert len(wf_view.steps) == 4 and wf_view.steps[-1]["tool_id"] == "image.watermark"
    wf_view.builder._move_step(3, -1)
    assert wf_view.steps[2]["tool_id"] == "image.watermark"
    wf_view.builder._remove_step(2)
    assert len(wf_view.steps) == 3

    wf_view.builder._open_tool_picker_dialog(replace_index=None)
    assert len(shown_dialogs) == 1
    assert _walk_layout_violations(shown_dialogs[-1].content) == []
    assert _walk_layout_violations(wf_view) == []

    # 3. 目录监控：可视化编辑器弹窗 + 新文件落盘真实自动运行流水线并落盘到 out_dir（无中间垃圾残留）
    watch_dir = tmp_path / "watch_in"
    out_dir = tmp_path / "watch_out"
    watch_dir.mkdir()
    fw_view = FolderWatcherView(page, cfg)
    assert "执行流程" in (fw_view.preset_preview_txt.value or "")
    fw_view._on_open_visual_pipeline_editor()
    assert len(shown_dialogs) == 2
    assert _walk_layout_violations(shown_dialogs[-1].content) == []
    assert _walk_layout_violations(fw_view) == []

    watcher = FolderWatcherService(cfg)
    watcher.add_rule("截图转WebP", str(watch_dir), str(out_dir), "图片发布优化", ["png"])
    sample_png = watch_dir / "shot1.png"
    Image.new("RGB", (400, 300), (80, 140, 220)).save(sample_png)
    triggered = watcher.scan_once()
    assert triggered == 1
    produced = list(out_dir.glob("*.webp"))
    assert len(produced) == 1 and produced[0].stat().st_size > 0
    assert not list(out_dir.glob(".wf_stage_*"))

    # 4. 验证 MCP mtools_local_ai 支持 model_api_spec 与带自定义采样率/格式/时长的 generate_audio
    gguf_svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService.instance(cfg)
    m_dir = cfg.get_data_dir() / "models" / "gguf" / "mcp_test"
    m_dir.mkdir(parents=True, exist_ok=True)
    m_file = m_dir / "music.gguf"
    m_file.write_bytes(b"FAKE")
    gguf_svc._save_installed_raw([
        {
            "id": "mcp/music:Q4_K_M",
            "title": "YuE2-MCP",
            "repo_id": "mcp/music",
            "capability": "music_gen",
            "quant": "Q4_K_M",
            "model_path": str(m_file),
            "size_bytes": 512,
            "managed": True,
        }
    ])

    spec_resp = json.loads(call_handler("mtools_local_ai", action="model_api_spec", model_id="mcp/music:Q4_K_M"))
    assert spec_resp["ok"] is True
    assert spec_resp["endpoint"] == "/v1/audio/music"
    assert any(p["name"] == "sample_rate" for p in spec_resp["supported_parameters"])

    seen_mcp_aud: dict = {}

    def _fake_aud(rec, prompt, **kw):
        seen_mcp_aud.update(kw)
        out_f = tmp_path / "mcp_out.mp3"
        out_f.write_bytes(b"MP3")
        return {"audio_path": str(out_f), "duration_s": 25.0, "sample_rate": 44100, "channels": 2, "format": "mp3", "cloned": False, "elapsed_s": 0.5}

    with patch.object(eng, "generate_audio", side_effect=_fake_aud):
        aud_resp = json.loads(
            call_handler(
                "mtools_local_ai",
                action="generate_audio",
                model_id="mcp/music:Q4_K_M",
                prompt="[verse] hello mcp",
                duration_seconds=25.0,
                sample_rate=44100,
                audio_format="mp3",
                channels=2,
            )
        )
    assert aud_resp["ok"] is True
    assert seen_mcp_aud["duration_seconds"] == 25.0
    assert seen_mcp_aud["target_sample_rate"] == 44100
    assert seen_mcp_aud["audio_format"] == "mp3"
    assert seen_mcp_aud["channels"] == 2


def test_model_capability_inference_modelscope_tags_and_stale_cache_healing(tmp_path: Path) -> None:
    """验证 ModelScope Tags/Tasks 字典解析、MiniMax-H3 视频/生图区分、独立 DiT 仓库及旧缓存自愈。"""
    from services.gguf_model_service import resolve_dynamic_capability

    # 1. 名称与混合格式标签（ModelScope Tasks 字典 + Tags 列表）准确区分视频、图片与配套文本编码器
    assert infer_repo_capability("unsloth/MiniMax-H3-GGUF") == "video_gen"
    assert infer_repo_capability("unsloth/MiniMax-H3-Image-GGUF") == "image_gen"
    assert infer_repo_capability("Abiray/MiniMax-H3-GGUF") == "video_gen"
    assert infer_repo_capability("Abiray/MiniMax-H3-Image-GGUF") == "image_gen"
    assert infer_repo_capability("mate1510/Qwen3-VL-32B-Instruct-MiniMax-H3-GGUF") == "vision"
    assert infer_repo_capability(
        "acme/Unknown-Gen-GGUF",
        [{"Name": "text-to-image-synthesis", "ChineseName": "文本生成图片"}],
    ) == "image_gen"
    assert infer_repo_capability(
        "acme/Unknown-Clip-GGUF",
        [{"Name": ""}, "video-generation"],
    ) == "video_gen"
    assert infer_repo_capability(
        "unsloth/MiniMax-H3-Image-GGUF",
        [{"Name": "text-to-image-synthesis"}, "minimax-h3", "image-generation"],
    ) == "image_gen"

    # 2. _query_modelscope_gguf 同时解析 Tags 与 Tasks 字典并透传 tags
    svc = GgufModelService(tmp_path / "data")
    fake_ms_payload = {
        "Data": {
            "Model": {
                "Models": [
                    {
                        "Path": "unsloth",
                        "Name": "MiniMax-H3-GGUF",
                        "Downloads": 5000,
                        "Tasks": [{"Name": "", "ChineseName": ""}],
                        "Tags": ["gguf", "text-to-video", "image-to-video", "video-generation"],
                    },
                    {
                        "Path": "unsloth",
                        "Name": "MiniMax-H3-Image-GGUF",
                        "Downloads": 4000,
                        "Tasks": [{"Name": "text-to-image-synthesis", "ChineseName": "文本生成图片"}],
                        "Tags": ["gguf", "minimax-h3", "image-generation", "text-to-image"],
                    },
                ]
            }
        }
    }

    class _FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return fake_ms_payload

    with patch("services.gguf_model_service.httpx.put", return_value=_FakeResp()):
        ms_rows = svc._query_modelscope_gguf("h3 GGUF")
    by_id = {r["repo_id"]: r for r in ms_rows}
    assert by_id["unsloth/MiniMax-H3-GGUF"]["capability"] == "video_gen"
    assert "video-generation" in by_id["unsloth/MiniMax-H3-GGUF"]["tags"]
    assert by_id["unsloth/MiniMax-H3-Image-GGUF"]["capability"] == "image_gen"
    assert "text-to-image-synthesis" in by_id["unsloth/MiniMax-H3-Image-GGUF"]["tags"]

    # 3. 合并 ModelScope（缺标签）与 HuggingFace（带明确标签）时保留非文本模态且不被旧缓存中的 chat 覆盖
    svc._record_repo_meta(
        "acme/Custom-Vid-GGUF",
        "chat",
        False,
        {"inputs": ["文字"], "outputs": ["文字"], "compact_label": "文字 → 文字"},
        resident_bytes=4 * (1024 ** 3),
    )
    with patch.object(
        svc,
        "_query_modelscope_gguf",
        return_value=[{
            "repo_id": "acme/Custom-Vid-GGUF",
            "source": "modelscope",
            "title": "Custom-Vid",
            "org": "acme",
            "capability": "chat",
            "tags": ["gguf"],
            "downloads": 100,
            "summary": "desc",
        }],
    ), patch.object(
        svc,
        "_query_huggingface_gguf",
        return_value=[{
            "repo_id": "acme/Custom-Vid-GGUF",
            "source": "huggingface",
            "title": "Custom-Vid",
            "org": "acme",
            "capability": "video_gen",
            "tags": ["gguf", "image-text-to-video"],
            "downloads": 200,
            "summary": "desc",
        }],
    ):
        feed = svc.fetch_official_feed(query="Custom-Vid", force_refresh=True)
    hit = next(x for x in feed if x["repo_id"] == "acme/Custom-Vid-GGUF")
    assert hit["capability"] == "video_gen"
    assert hit["io_modalities"]["outputs"] == ["视频"]

    # 4. 独立 DiT 仓库文件树解析：text_encoders/qwen3vl 归类为配套编码器，不顶替主权重 unet/MiniMax-H3-FL2VA
    fake_h3_files = [
        {"path": "text_encoders/qwen3vl_32b_minimax_h3-Q4_K_M.gguf", "size": 2 * (1024 ** 3), "sha256": "s_te"},
        {"path": "unet/MiniMax-H3-FL2VA-Q4_K_M.gguf", "size": 8 * (1024 ** 3), "sha256": "s_main"},
    ]
    with patch.object(svc, "_list_remote_repo_files", return_value=("modelscope", fake_h3_files)):
        inspected = svc.inspect_repo_variants("Abiray/MiniMax-H3-GGUF", source="modelscope")
    assert inspected["capability"] == "video_gen"
    assert inspected["io_modalities"]["outputs"] == ["视频"]
    assert inspected["te"] and "text_encoders/" in inspected["te"]["path"]
    assert len(inspected["variants"]) == 1
    assert "MiniMax-H3-FL2VA-Q4_K_M.gguf" in inspected["variants"][0]["display_file"]

    # 5. 已安装清单中的历史误标 chat 自动自愈为 video_gen；用户手动修改为 chat 时则予以尊重
    h3_local = tmp_path / "minimax_h3_fl2va_pruned-Q4_K.gguf"
    h3_local.write_bytes(b"FAKE_GGUF")
    assert resolve_dynamic_capability(
        "unsloth/MiniMax-H3-GGUF minimax_h3_fl2va_pruned-Q4_K",
        main_meta={"diffusion_layout": "standalone_dit", "has_5d_video_tensors": False},
    ) == "video_gen"
    svc._save_installed_raw([
        {
            "id": "unsloth/MiniMax-H3-GGUF:Q4_K",
            "title": "MiniMax-H3-GGUF (Q4_K)",
            "repo_id": "unsloth/MiniMax-H3-GGUF",
            "source": "modelscope",
            "capability": "chat",
            "quant": "Q4_K",
            "model_path": str(h3_local),
            "shard_paths": [str(h3_local)],
            "size_bytes": 9,
            "managed": True,
        }
    ])
    healed = svc.list_installed_models()
    assert healed[0]["capability"] == "video_gen"

    # 手动覆盖后不再自动改写
    assert svc.update_installed_model_capability("unsloth/MiniMax-H3-GGUF:Q4_K", "chat") is True
    assert svc.list_installed_models()[0]["capability"] == "chat"


def test_unlimited_svg_image_to_svg_protocol_and_ui_helpers(tmp_path: Path) -> None:
    """回归：Unlimited-SVG 精准识别为图转矢量视觉模型，执行 2048x2048 灰底预处理、单轮 SVG: 协议、零误杀多路径 SVG 与产物管理。"""
    import base64
    import io
    from PIL import Image

    from services.gguf_model_service import (
        GgufModelService,
        OFFICIAL_SEED_REPOS,
        is_image_to_svg_model,
        resolve_model_io_modalities,
    )
    from services.local_ai_api_server import build_model_api_spec
    from services.local_ai_engine_service import (
        LocalAiEngineService,
        encode_image_for_unlimited_svg,
        prepare_unlimited_svg_messages,
    )
    from views.ai.local_ai_view import _inspect_svg_preview_meta, _strip_svg_block_from_markdown

    # 1. 官方种子列表与模态解析：Unlimited-SVG 为 图片 -> SVG，普通文本代码模型切为 svg 时保持 文字 -> SVG
    seed_svg = next(r for r in OFFICIAL_SEED_REPOS if r["repo_id"] == "markldn/Unlimited-SVG-GGUF")
    assert is_image_to_svg_model(seed_svg) is True
    io_seed = resolve_model_io_modalities(seed_svg)
    assert io_seed["inputs"] == ["图片"]
    assert io_seed["outputs"] == ["SVG"]

    text_svg_rec = {
        "id": "qwen/Qwen3-Coder-7B:Q4_K_M",
        "repo_id": "qwen/Qwen3-Coder-7B-GGUF",
        "title": "Qwen3-Coder-7B",
        "capability": "svg",
        "gguf_meta": {"architecture": "qwen3"},
    }
    assert is_image_to_svg_model(text_svg_rec) is False
    io_text_svg = resolve_model_io_modalities(text_svg_rec)
    assert io_text_svg["inputs"] == ["文字"]
    assert io_text_svg["outputs"] == ["SVG"]

    # 旧缓存中把 Unlimited-SVG 标为 文字输入 时自动自愈为 图片输入
    svc = GgufModelService(tmp_path / "data")
    svc._record_repo_meta(
        "markldn/Unlimited-SVG-GGUF",
        "svg",
        True,
        {"capability": "svg", "inputs": ["文字"], "outputs": ["SVG"]},
        resident_bytes=3951234080,
    )
    healed_cache = svc._load_meta_cache()
    assert healed_cache["markldn/unlimited-svg-gguf"]["io_modalities"]["inputs"] == ["图片"]

    # 2. 图片预处理：透明底先合成纯白底（不变黑），再居中 pad 至 2048x2048 灰底 (127, 127, 127)
    rgba_im = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    for x in range(80, 120):
        for y in range(30, 70):
            rgba_im.putpixel((x, y), (220, 30, 30, 255))
    src_png = tmp_path / "icon.png"
    rgba_im.save(src_png, format="PNG")

    uri = encode_image_for_unlimited_svg(src_png)
    assert uri.startswith("data:image/png;base64,")
    decoded = Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1])))
    assert decoded.size == (2048, 2048)
    # 顶部 padding 区为中性灰 (127, 127, 127)
    assert decoded.getpixel((1024, 10)) == (127, 127, 127)
    # 原图透明背景处已被合成为纯白 (255, 255, 255)
    assert decoded.getpixel((50, 1024)) == (255, 255, 255)
    # 原图中心红色区域保持红色
    r_c, g_c, b_c = decoded.getpixel((1024, 1024))
    assert r_c > 200 and g_c < 50 and b_c < 50

    # 同样支持 data URI 二次规整
    uri_from_data = encode_image_for_unlimited_svg(uri)
    assert uri_from_data.startswith("data:image/png;base64,")

    # 3. 协议规整：剔除 system 与历史多轮消息，仅保留最新带图消息 + "SVG:"
    prepared = prepare_unlimited_svg_messages([
        {"role": "system", "content": "You are an expert vector graphics designer."},
        {"role": "user", "content": "生成一个火箭图标"},
        {"role": "assistant", "content": "[0, 128]X"},
        {"role": "user", "content": "帮我转矢量", "images": [str(src_png)]},
    ])
    assert len(prepared) == 1
    assert prepared[0]["role"] == "user"
    assert prepared[0]["content"][0]["type"] == "image_url"
    assert prepared[0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert prepared[0]["content"][1] == {"type": "text", "text": "SVG:"}

    with pytest.raises(ValueError, match="图转矢量"):
        prepare_unlimited_svg_messages([{"role": "user", "content": "只发文字没有图"}])

    # 4. 流式推理：校验采样参数并确保多路径相似 <path> 不会被数字掩码复读截断器误杀
    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService(cfg)
    eng._llama_port = 18080

    class _AliveProc:
        def poll(self):
            return None

    eng._llama_proc = _AliveProc()
    eng._loaded_model = {
        "id": "markldn/Unlimited-SVG-GGUF:Q8_0",
        "title": "Unlimited-SVG-GGUF (Q8_0)",
        "repo_id": "markldn/Unlimited-SVG-GGUF",
        "capability": "svg",
        "mmproj_path": str(tmp_path / "mmproj.gguf"),
        "gguf_meta": {"architecture": "deepseek2-ocr", "context_length": 32768},
    }

    # 构造 12 条结构高度相似但坐标递增的 <path>（若开启数字掩码复读检测必被误杀）
    many_paths = "\n".join(
        f'  <path fill="#{10 + i:02x}{20 + i:02x}{30 + i:02x}" d="M{100 + i * 10} {120 + i * 10}L{300 + i * 10} {120 + i * 10}L{300 + i * 10} {260 + i * 10}L{100 + i * 10} {260 + i * 10}Z"/>'
        for i in range(12)
    )
    full_svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">\n{many_paths}\n</svg>'
    captured_payload: dict = {}

    class _FakeStreamResp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_lines(self):
            step = 18
            for off in range(0, len(full_svg), step):
                chunk = full_svg[off : off + step]
                yield "data: " + json.dumps({"choices": [{"delta": {"content": chunk}}]})
            yield "data: [DONE]"

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url, json=None):
            captured_payload.update(json or {})
            return _FakeStreamResp()

    with patch("services.local_ai_engine_service.httpx.Client", _FakeClient):
        res = eng.stream_chat_completion(
            [
                {"role": "system", "content": "should be stripped"},
                {"role": "user", "content": "", "images": [str(src_png)]},
            ],
            temperature=0.0,
            max_tokens=0,
            enable_thinking=True,
        )

    assert captured_payload["temperature"] == 0.0
    assert captured_payload["top_p"] == 1.0
    assert captured_payload["top_k"] == 0
    assert captured_payload["min_p"] == 0.0
    assert captured_payload["repeat_penalty"] == 1.0
    assert captured_payload["max_tokens"] == -1
    assert "chat_template_kwargs" not in captured_payload
    assert len(captured_payload["messages"]) == 1
    assert captured_payload["messages"][0]["content"][1] == {"type": "text", "text": "SVG:"}
    assert res["svg_code"] == full_svg

    # 5. API 文档与 SVG 产物保存/元信息/清理校验
    spec = build_model_api_spec(
        eng._loaded_model,
        base_url="http://127.0.0.1:18765/v1",
    )
    assert spec["traits"][1]["value"] == "图片"
    assert "SVG:" in spec["examples"]["python"]

    saved_svg_path = eng.save_svg_artifact(res["svg_code"])
    assert Path(saved_svg_path).is_file()
    assert Path(saved_svg_path).read_text(encoding="utf-8") == full_svg
    meta_str = _inspect_svg_preview_meta(full_svg)
    assert "1024×1024" in meta_str and "12 个矢量元素" in meta_str
    assert _strip_svg_block_from_markdown(f"```xml\n{full_svg}\n```", full_svg) == ""
    assert _strip_svg_block_from_markdown(f"完成：\n{full_svg}", full_svg) == "完成："

    media_del, _ = eng.list_session_managed_artifacts(
        removed_sessions=[{"messages": [{"svg_path": saved_svg_path}]}],
        remaining_sessions=[],
    )
    assert Path(saved_svg_path).resolve() in media_del


def test_multimodal_reference_policies_all_model_families() -> None:
    from services.gguf_model_service import resolve_model_io_modalities, resolve_model_reference_policy

    # 1. Z-Image / Z-Image-Turbo：单底图重绘 init_img (限 1 张，不支持 -r)，Z-Image-L2P：纯文生图 (0 张)
    z_turbo = resolve_model_reference_policy({
        "repo_id": "wbruna/Z-Image-Turbo-sdcpp-GGUF",
        "title": "Z-Image-Turbo",
        "capability": "image_gen",
    })
    assert z_turbo["mode"] == "z_image_init"
    assert z_turbo["image_role"] == "init_img"
    assert z_turbo["max_images"] == 1
    assert z_turbo["supports_strength"] is True

    z_l2p = resolve_model_reference_policy({
        "repo_id": "demo/Z-Image-L2P-GGUF",
        "title": "z_image_l2p_q4",
        "capability": "image_gen",
    })
    assert z_l2p["mode"] == "t2i_only"
    assert z_l2p["max_images"] == 0

    # 2. 多参考图编辑模型：Flux.3 Klein / Flux Kontext / Qwen-Image / MiniMax-H3-Image -> 1~4 张 ref_images (-r)
    for rid in ("unsloth/flux-3-image-klein-GGUF", "city96/FLUX.1-Kontext-dev-gguf", "Qwen/Qwen-Image-Edit-GGUF", "MiniMaxAI/MiniMax-H3-Image-GGUF"):
        pol = resolve_model_reference_policy({"repo_id": rid, "capability": "image_gen"})
        assert pol["mode"] == "multi_ref_image"
        assert pol["image_role"] == "ref_images"
        assert pol["max_images"] == 4
        assert pol["supports_strength"] is False

    # 3. 视频模型全变体分流：T2V / I2V / FL2VA(首尾帧) / Ref2VA(全模态) / S2V(语音驱动) / VACE(控制视频)
    t2v = resolve_model_reference_policy({"repo_id": "calcuis/wan2.1_t2v_1.3b_gguf", "capability": "video_gen"})
    assert t2v["mode"] == "t2v_only" and t2v["max_images"] == 0 and t2v["max_videos"] == 0

    fl2va = resolve_model_reference_policy({
        "repo_id": "ChrisColeTech/minimax-h3-turbo-GGUF",
        "title": "minimax_h3_fl2va_turbo_Q4_K_M.gguf",
        "capability": "video_gen",
    })
    assert fl2va["mode"] == "first_last_frame"
    assert fl2va["max_images"] == 2
    assert fl2va["supports_end_image"] is True
    assert fl2va["max_videos"] == 0

    ref2va_rec = {"repo_id": "MiniMaxAI/MiniMax-H3-Ref2VA-GGUF", "capability": "video_gen"}
    ref2va_io = resolve_model_io_modalities(ref2va_rec)
    ref2va_pol = resolve_model_reference_policy(ref2va_rec)
    assert ref2va_io["inputs"] == ["文字", "图片", "视频", "语音"]
    assert ref2va_pol["mode"] == "ref2va"
    assert ref2va_pol["max_images"] == 4 and ref2va_pol["max_videos"] == 2 and ref2va_pol["max_audios"] == 2

    s2v_pol = resolve_model_reference_policy({"repo_id": "Wan-AI/Wan2.2-S2V-14B-GGUF", "capability": "video_gen"})
    assert s2v_pol["mode"] == "speech_to_video"
    assert s2v_pol["max_images"] == 1 and s2v_pol["supports_end_image"] is False
    assert s2v_pol["max_audios"] == 1 and s2v_pol["audio_role"] == "driving_audio"

    ctrl_pol = resolve_model_reference_policy({"repo_id": "Wan-AI/Wan2.1-VACE-1.3B-GGUF", "capability": "video_gen"})
    assert ctrl_pol["mode"] == "control_video" and ctrl_pol["max_videos"] == 1 and ctrl_pol["video_role"] == "control_video"

    # 4. 视觉 / Omni 模型按上下文窗口阶梯扩容 + 语音克隆 vs 固定音色 TTS
    vl_4k = resolve_model_reference_policy({"repo_id": "Qwen/Qwen3-VL-4B-GGUF", "capability": "vision", "has_mmproj": True}, ctx_size=4096)
    vl_128k = resolve_model_reference_policy({"repo_id": "Qwen/Qwen3-VL-4B-GGUF", "capability": "vision", "has_mmproj": True}, ctx_size=131072)
    assert vl_4k["max_images"] == 2 and vl_4k["vlm_max_video_frames"] == 4
    assert vl_128k["max_images"] == 12 and vl_128k["vlm_max_video_frames"] == 12

    omni = resolve_model_reference_policy({"repo_id": "openbmb/MiniCPM-o-2_6-gguf", "capability": "vision", "has_mmproj": True}, ctx_size=32768)
    assert omni["mode"] == "omni_chat" and omni["max_audios"] == 2 and omni["audio_role"] == "omni_audio"

    kokoro = resolve_model_reference_policy({"repo_id": "ggml-org/Kokoro-82M-GGUF", "capability": "tts"})
    chatterbox = resolve_model_reference_policy({"repo_id": "ggml-org/chatterbox-GGUF", "capability": "tts"})
    assert kokoro["max_audios"] == 0
    assert chatterbox["max_audios"] == 1 and chatterbox["max_audio_duration_s"] == 25.0


def test_multimodal_asset_preprocessors_and_engine_cli_enforcement(tmp_path: Path) -> None:
    import array
    import io as _io
    import wave as _wave
    import cv2
    import numpy as np
    import pytest
    from PIL import Image
    from services.local_ai_engine_service import (
        LocalAiEngineService,
        compute_adaptive_vlm_image_max_side,
        encode_audio_for_omni,
        prepare_reference_audio,
        prepare_reference_image_for_sd,
        prepare_reference_video_for_sd,
    )

    # 1. 自适应多图长边阶梯
    assert compute_adaptive_vlm_image_max_side(1536, 1) == 1536
    assert compute_adaptive_vlm_image_max_side(1536, 4) == 1152
    assert compute_adaptive_vlm_image_max_side(1536, 7) == 896
    assert compute_adaptive_vlm_image_max_side(1536, 12) == 768

    # 2. 参考图透明转白底 & 首尾帧精确对齐尺寸 & 多参考图 16px 对齐降采样
    rgba_src = tmp_path / "src_rgba.png"
    Image.new("RGBA", (1801, 901), (0, 0, 0, 0)).save(rgba_src)
    norm_init = prepare_reference_image_for_sd(rgba_src, tmp_path / "out_i", role="init_img", target_w=768, target_h=512)
    with Image.open(norm_init) as im_i:
        assert im_i.mode == "RGB"
        assert im_i.size == (768, 512)
        assert im_i.getpixel((10, 10)) == (255, 255, 255)

    norm_ref = prepare_reference_image_for_sd(rgba_src, tmp_path / "out_r", role="ref_images", max_side=1024)
    with Image.open(norm_ref) as im_r:
        assert im_r.mode == "RGB"
        assert max(im_r.size) <= 1024
        assert im_r.size[0] % 16 == 0 and im_r.size[1] % 16 == 0

    # 3. 控制视频自动抽帧为帧序列目录
    vid_in = tmp_path / "dance.mp4"
    vw = cv2.VideoWriter(str(vid_in), cv2.VideoWriter_fourcc(*"mp4v"), 12.0, (160, 120))
    for k in range(18):
        vw.write(np.full((120, 160, 3), k * 10, dtype=np.uint8))
    vw.release()
    frames_dir = prepare_reference_video_for_sd(
        vid_in, tmp_path / "out_v", role="control_video", target_w=128, target_h=96, target_fps=6, max_duration_s=1.0
    )
    assert frames_dir.is_dir()
    extracted = sorted(frames_dir.glob("frame_*.png"))
    assert 4 <= len(extracted) <= 7
    with Image.open(extracted[0]) as f0:
        assert f0.size == (128, 96)

    # 4. 参考音频过短拦截 + 超长立体声 WAV 自动截取与单声道重采样 + Omni input_audio 编码
    def _write_wav(p: Path, dur_s: float, sr: int = 16000, ch: int = 2) -> None:
        n = int(round(dur_s * sr))
        pcm = array.array("h", [1200] * (n * ch))
        with _wave.open(str(p), "wb") as wf:
            wf.setnchannels(ch)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())

    short_wav = tmp_path / "short.wav"
    _write_wav(short_wav, 0.3)
    with pytest.raises(ValueError, match="时长过短"):
        prepare_reference_audio(short_wav, tmp_path / "aud_err", min_duration_s=0.8, max_duration_s=25.0)

    long_wav = tmp_path / "long_stereo.wav"
    _write_wav(long_wav, 30.0, sr=16000, ch=2)
    norm_wav, out_dur, trimmed = prepare_reference_audio(
        long_wav, tmp_path / "aud_ok", min_duration_s=0.8, max_duration_s=25.0, target_sr=24000
    )
    assert trimmed is True
    assert 24.8 <= out_dur <= 25.2
    with _wave.open(str(norm_wav), "rb") as wf_check:
        assert wf_check.getnchannels() == 1
        assert wf_check.getframerate() == 24000

    omni_part = encode_audio_for_omni(long_wav, max_duration_s=4.0)
    assert omni_part["type"] == "input_audio"
    assert omni_part["input_audio"]["format"] == "wav"
    assert len(omni_part["input_audio"]["data"]) > 200

    # 5. sd-cli 命令组装与越界拦截：Z-Image-Turbo / Flux.3 多图 / FL2VA 首尾帧
    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService(cfg)
    fake_sd = tmp_path / "sd-cli"
    fake_sd.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_model = tmp_path / "model.gguf"
    fake_model.write_bytes(b"GGUF\x03\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00")
    img_a = tmp_path / "a.png"
    img_b = tmp_path / "b.png"
    img_c = tmp_path / "c.png"
    for ip in (img_a, img_b, img_c):
        Image.new("RGB", (256, 256), (90, 120, 150)).save(ip)

    captured_cmds: list[list[str]] = []

    class _FakeProc:
        def __init__(self, cmd, **kwargs):
            captured_cmds.append(list(cmd))
            if "-o" in cmd:
                out_f = Path(cmd[cmd.index("-o") + 1])
                out_f.parent.mkdir(parents=True, exist_ok=True)
                out_f.write_bytes(b"ok")
            self.stdin = None
            self.stdout = _io.BytesIO(b"")
            self.stderr = None
            self.pid = 99999

        def wait(self, timeout=None):
            return 0

        def poll(self):
            return 0

    z_rec = {
        "id": "z-image-turbo",
        "repo_id": "wbruna/Z-Image-Turbo-sdcpp-GGUF",
        "title": "Z-Image-Turbo",
        "capability": "image_gen",
        "model_path": str(fake_model),
        "vae_path": str(fake_model),
        "te_path": str(fake_model),
    }
    flux3_rec = {
        "id": "flux-3-image-klein",
        "repo_id": "unsloth/flux-3-image-klein-GGUF",
        "title": "flux-3-image-klein",
        "capability": "image_gen",
        "model_path": str(fake_model),
        "vae_path": str(fake_model),
        "te_path": str(fake_model),
    }
    fl2va_rec = {
        "id": "minimax-h3-fl2va",
        "repo_id": "ChrisColeTech/minimax-h3-turbo-GGUF",
        "title": "minimax_h3_fl2va_turbo_Q4_K_M",
        "capability": "video_gen",
        "model_path": str(fake_model),
        "vae_path": str(fake_model),
        "te_path": str(fake_model),
    }

    with (
        patch.object(eng, "_resolve_engine_binary", return_value=fake_sd),
        patch("services.gguf_model_service.GgufModelService.ensure_diffusion_companions", side_effect=lambda r, **kw: r),
        patch("services.local_ai_engine_service.subprocess.Popen", _FakeProc),
    ):
        # Z-Image-Turbo：单图走 -i --strength 且 CFG 自动为 1.00；传 2 张参考图立即拦截
        eng.generate_image(z_rec, "a cat", width=512, height=512, init_image=img_a, strength=0.65)
        z_cmd = captured_cmds[-1]
        assert z_cmd[z_cmd.index("--cfg-scale") + 1] == "1.00"
        assert "-i" in z_cmd and "-r" not in z_cmd
        assert z_cmd[z_cmd.index("--strength") + 1] == "0.65"

        with pytest.raises(ValueError, match="仅支持 1 张参考底图"):
            eng.generate_image(z_rec, "a cat", ref_images=[img_a, img_b])

        # Flux.3 Klein：3 张参考图走连续 3 个 -r
        eng.generate_image(flux3_rec, "combine style and character", width=512, height=512, ref_images=[img_a, img_b, img_c])
        f3_cmd = captured_cmds[-1]
        assert f3_cmd.count("-r") == 3
        assert "-i" not in f3_cmd

        # MiniMax-H3 FL2VA：首帧 -i + 尾帧 --end-img，且拒绝参考视频
        eng.generate_video(fl2va_rec, "smooth transition", width=512, height=288, init_image=img_a, end_image=img_b)
        fl_cmd = captured_cmds[-1]
        assert "-i" in fl_cmd and "--end-img" in fl_cmd

        with pytest.raises(ValueError, match="不支持视频参考输入"):
            eng.generate_video(fl2va_rec, "bad video ref", ref_videos=[vid_in])


def test_local_ai_view_dynamic_reference_slots_and_drop_enforcement(tmp_path: Path) -> None:
    from PIL import Image

    cfg = _TempConfig(tmp_path)
    page = _fake_page()
    page._surface_config = cfg
    view = LocalAiView(page, cfg)

    imgs = []
    for i in range(5):
        p = tmp_path / f"r_{i}.png"
        Image.new("RGB", (64, 64), (i * 40, 100, 150)).save(p)
        imgs.append(p)

    # 1. Flux.3 多图参考模式下拖入 5 张图片自动保留前 4 张并隐藏重绘强度
    flux_rec = {"id": "m_flux3", "repo_id": "unsloth/flux-3-image-klein-GGUF", "title": "flux-3-image-klein", "capability": "image_gen"}
    with patch.object(view, "_active_model_record", return_value=flux_rec):
        view._sync_composer_for_capability()
        view.add_files(imgs)
        assert len(view._pending_ref_images) == 4
        assert view.img_strength_dropdown.visible is False
        assert "4/4" in str(view.init_img_btn.content)

    # 2. 切换到 Z-Image 时，待发送队列自动从 4 张收敛至 1 张并展示重绘强度选择框
    z_rec = {"id": "m_zimg", "repo_id": "wbruna/Z-Image-Turbo-sdcpp-GGUF", "title": "Z-Image-Turbo", "capability": "image_gen"}
    with patch.object(view, "_active_model_record", return_value=z_rec):
        view._sync_composer_for_capability()
        assert len(view._pending_ref_images) == 1
        assert view.img_strength_dropdown.visible is True

    # 3. 切换到 FL2VA 首尾帧视频模型：显示「首帧图」与「尾帧图」双按钮，拖入第 2 张图片自动填入尾帧槽位
    fl2va_rec = {"id": "m_fl2va", "repo_id": "ChrisColeTech/minimax-h3-turbo-GGUF", "title": "minimax_h3_fl2va_turbo", "capability": "video_gen"}
    with patch.object(view, "_active_model_record", return_value=fl2va_rec):
        view._pending_ref_images.clear()
        view._pending_end_image = ""
        view._sync_composer_for_capability()
        assert view.video_init_btn.visible is True
        assert view.video_end_btn.visible is True
        assert view.video_ref_vid_btn.visible is False
        view.add_files([imgs[0], imgs[1]])
        assert view._pending_ref_images == [str(imgs[0])]
        assert view._pending_end_image == str(imgs[1])


def test_zero_name_dynamic_gguf_binary_multimodal_adaptation(tmp_path: Path) -> None:
    """验证完全未知命名/重命名的自定义 GGUF 模型仅凭二进制 KV 头与张量签名即可动态推导出精准多模态参考策略。"""
    from services.gguf_model_service import resolve_model_reference_policy
    from services.local_ai_engine_service import resolve_video_timing

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)

    def _mk_dir(sub: str) -> Path:
        d = tmp_path / sub
        d.mkdir(parents=True, exist_ok=True)
        return d

    # 1. 匿名全模态 Omni 模型：双编码器 mmproj (vision + audio) + 紧凑视觉分块 (896 / (14*4) = 16x16 = 256 tokens/图)
    d_omni = _mk_dir("anon_01")
    (d_omni / "backbone_a.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "mystery_llm"), ("mystery_llm.context_length", 16384)],
            [("token_embd.weight", (2048, 64000))],
        )
    )
    (d_omni / "adapter_a.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [
                ("general.architecture", "clip"),
                ("general.type", "mmproj"),
                ("clip.has_vision_encoder", True),
                ("clip.has_audio_encoder", True),
                ("clip.vision.image_size", 896),
                ("clip.vision.patch_size", 14),
                ("clip.vision.spatial_merge_size", 4),
            ],
            [("v.blk.0.weight", (1024, 1024)), ("a.blk.0.weight", (512, 512))],
        )
    )
    rec_omni = svc.import_local_gguf(d_omni / "backbone_a.gguf")
    assert rec_omni["capability"] == "vision"
    assert rec_omni["io_modalities"]["inputs"] == ["文字", "图片", "视频", "语音"]
    assert rec_omni["reference_policy"]["mode"] == "omni_chat"
    assert rec_omni["reference_policy"]["est_tokens_per_image"] == 256
    assert rec_omni["reference_policy"]["max_images"] == 12
    assert rec_omni["reference_policy"]["max_audios"] == 2 or rec_omni["reference_policy"]["max_audios"] == 1

    # 对比：高开销无空间合并 ViT (1024 / 14 -> >2500 tokens/图) 在 4096 上下文下自动动态收敛为最多 1 张图片防爆上下文
    d_heavy_vl = _mk_dir("anon_01b")
    (d_heavy_vl / "backbone_b.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "llama"), ("llama.context_length", 4096)],
            [("token_embd.weight", (2048, 32000))],
        )
    )
    (d_heavy_vl / "mmproj_b.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [
                ("general.architecture", "clip"),
                ("general.type", "mmproj"),
                ("clip.has_vision_encoder", True),
                ("clip.vision.image_size", 1024),
                ("clip.vision.patch_size", 14),
                ("clip.vision.spatial_merge_size", 1),
            ],
            [("v.blk.0.weight", (1024, 1024))],
        )
    )
    rec_heavy = svc.import_local_gguf(d_heavy_vl / "backbone_b.gguf")
    assert rec_heavy["reference_policy"]["max_images"] == 1

    # 2. 匿名纯语音理解对话模型 (如 Voxtral / Qwen2-Audio)：仅输入音频投影，不误判为 TTS，自动隐藏图片按钮并开启语音输入
    d_aud_llm = _mk_dir("anon_02")
    (d_aud_llm / "core.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "llama"), ("llama.context_length", 8192)],
            [("token_embd.weight", (2048, 32000))],
        )
    )
    (d_aud_llm / "mmproj.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [
                ("general.architecture", "clip"),
                ("general.type", "mmproj"),
                ("clip.has_audio_encoder", True),
                ("clip.audio.projector_type", "voxtral"),
            ],
            [("a.blk.0.weight", (768, 768))],
        )
    )
    rec_aud_llm = svc.import_local_gguf(d_aud_llm / "core.gguf")
    assert rec_aud_llm["capability"] == "vision"
    assert rec_aud_llm["io_modalities"]["inputs"] == ["文字", "语音"]
    assert rec_aud_llm["reference_policy"]["mode"] == "audio_chat"
    assert rec_aud_llm["reference_policy"]["max_images"] == 0
    assert rec_aud_llm["reference_policy"]["max_audios"] == 1

    # 3. 匿名扩散生图模型：靠张量签名区分 Z-Image (1张 init_img)、Z-Image-L2P (0张 t2i_only) 与多参考图 DiT (4张 ref_images)
    d_z1 = _mk_dir("anon_03_z")
    (d_z1 / "painter_v1.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [],
            [("z_image.layers.0.weight", (3072, 3072)), ("z_image.noise_refiner.0.weight", (3072, 3072))],
        )
    )
    rec_z1 = svc.import_local_gguf(d_z1 / "painter_v1.gguf")
    assert rec_z1["capability"] == "image_gen"
    assert rec_z1["reference_policy"]["mode"] == "z_image_init"
    assert rec_z1["reference_policy"]["max_images"] == 1
    assert rec_z1["reference_policy"]["image_role"] == "init_img"
    assert rec_z1["reference_policy"]["supports_strength"] is True

    d_zl2p = _mk_dir("anon_03_zl2p")
    (d_zl2p / "painter_v2.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [],
            [("z_image_l2p.layers.0.weight", (3072, 3072))],
        )
    )
    rec_zl2p = svc.import_local_gguf(d_zl2p / "painter_v2.gguf")
    assert rec_zl2p["capability"] == "image_gen"
    assert rec_zl2p["io_modalities"]["inputs"] == ["文字"]
    assert rec_zl2p["reference_policy"]["mode"] == "t2i_only"
    assert rec_zl2p["reference_policy"]["max_images"] == 0

    d_mref = _mk_dir("anon_03_mref")
    (d_mref / "painter_v3.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "flux")],
            [
                ("single_blocks.0.linear1.weight", (3072, 12288)),
                ("emb_in.image_cond.weight", (64, 3072)),
                ("ref_time_in.in_layer.weight", (256, 3072)),
            ],
        )
    )
    rec_mref = svc.import_local_gguf(d_mref / "painter_v3.gguf")
    assert rec_mref["capability"] == "image_gen"
    assert rec_mref["reference_policy"]["mode"] == "multi_ref_image"
    assert rec_mref["reference_policy"]["image_role"] == "ref_images"
    assert rec_mref["reference_policy"]["max_images"] == 4
    assert rec_mref["reference_policy"]["supports_strength"] is False

    # 4. 匿名视频生成 DiT：靠张量与输入潜空间通道自动区分 T2V / I2V / FLF2V / VACE / S2V / LTX2(H3)
    d_vt2v = _mk_dir("anon_04_t2v")
    (d_vt2v / "motion_a.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "wan")],
            [("patch_embedding.weight", (2, 2, 1, 16, 1536)), ("blocks.0.attn.weight", (1536, 1536))],
        )
    )
    rec_vt2v = svc.import_local_gguf(d_vt2v / "motion_a.gguf")
    assert rec_vt2v["capability"] == "video_gen"
    assert rec_vt2v["reference_policy"]["mode"] == "t2v_only"
    assert rec_vt2v["reference_policy"]["max_images"] == 0

    d_vi2v = _mk_dir("anon_04_i2v")
    (d_vi2v / "motion_b.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "wan")],
            [("patch_embedding.weight", (2, 2, 1, 36, 1536)), ("img_emb.proj.0.weight", (1280, 1536))],
        )
    )
    rec_vi2v = svc.import_local_gguf(d_vi2v / "motion_b.gguf")
    assert rec_vi2v["reference_policy"]["mode"] == "first_frame"
    assert rec_vi2v["reference_policy"]["max_images"] == 1

    d_vflf = _mk_dir("anon_04_flf")
    (d_vflf / "motion_c.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "wan")],
            [("patch_embedding.weight", (2, 2, 1, 36, 1536)), ("img_emb.emb_pos", (514, 1280))],
        )
    )
    rec_vflf = svc.import_local_gguf(d_vflf / "motion_c.gguf")
    assert rec_vflf["reference_policy"]["mode"] == "first_last_frame"
    assert rec_vflf["reference_policy"]["max_images"] == 2
    assert rec_vflf["reference_policy"]["supports_end_image"] is True

    d_vvace = _mk_dir("anon_04_vace")
    (d_vvace / "motion_d.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "wan")],
            [("patch_embedding.weight", (2, 2, 1, 16, 1536)), ("vace_blocks.0.attn.weight", (1536, 1536))],
        )
    )
    rec_vvace = svc.import_local_gguf(d_vvace / "motion_d.gguf")
    assert rec_vvace["reference_policy"]["mode"] == "control_video"
    assert rec_vvace["reference_policy"]["max_videos"] == 1
    assert rec_vvace["reference_policy"]["video_role"] == "control_video"

    d_vs2v = _mk_dir("anon_04_s2v")
    (d_vs2v / "motion_e.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "wan")],
            [("patch_embedding.weight", (2, 2, 1, 16, 1536)), ("audio_injector.0.weight", (1536, 1536))],
        )
    )
    rec_vs2v = svc.import_local_gguf(d_vs2v / "motion_e.gguf")
    assert rec_vs2v["reference_policy"]["mode"] == "speech_to_video"
    assert rec_vs2v["reference_policy"]["max_audios"] == 1
    assert rec_vs2v["reference_policy"]["audio_role"] == "driving_audio"

    d_vh3 = _mk_dir("anon_04_av")
    (d_vh3 / "motion_f.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "ltx2")],
            [
                ("blocks.0.attn.weight", (5376, 5376)),
                ("video_patch_proj.weight", (96, 5376)),
                ("audio_patch_proj.weight", (32, 5376)),
            ],
        )
    )
    rec_vh3 = svc.import_local_gguf(d_vh3 / "motion_f.gguf")
    assert rec_vh3["capability"] == "video_gen"
    assert rec_vh3["reference_policy"]["mode"] == "first_last_frame"
    assert rec_vh3["reference_policy"]["supports_end_image"] is True
    assert resolve_video_timing(rec_vh3, duration_seconds=2.0) == (56, 24, 2.33)
    # 挂载音频 VAE 权重后自动升级为全模态 Ref2VA
    fake_avae = d_vh3 / "avae.safetensors"
    fake_avae.write_bytes(b"AVAE")
    pol_vh3_ref = resolve_model_reference_policy({**rec_vh3, "audio_vae_path": str(fake_avae)})
    assert pol_vh3_ref["mode"] == "ref2va"
    assert pol_vh3_ref["max_images"] == 4 and pol_vh3_ref["max_videos"] == 2 and pol_vh3_ref["max_audios"] == 2

    # 5. 匿名 TTS 模型：靠 mmproj 说话人编码器张量与内嵌音色表区分声音克隆 vs 固定音色
    d_tts_fix = _mk_dir("anon_05_fix")
    (d_tts_fix / "synth_a.gguf").write_bytes(
        _build_synthetic_gguf_bytes([("general.architecture", "llama")], [("token_embd.weight", (512, 4096))])
    )
    (d_tts_fix / "mmproj_a.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "clip"), ("general.type", "mmproj"), ("clip.has_gen_audio_encoder", True)],
            [("a.gen.0.weight", (512, 512)), ("voice.narrator.emb", (1, 256))],
        )
    )
    rec_tts_fix = svc.import_local_gguf(d_tts_fix / "synth_a.gguf")
    assert rec_tts_fix["capability"] == "tts"
    assert rec_tts_fix["reference_policy"]["mode"] == "fixed_voice"
    assert rec_tts_fix["reference_policy"]["max_audios"] == 0

    d_tts_cln = _mk_dir("anon_05_cln")
    (d_tts_cln / "synth_b.gguf").write_bytes(
        _build_synthetic_gguf_bytes([("general.architecture", "llama")], [("token_embd.weight", (512, 4096))])
    )
    (d_tts_cln / "mmproj_b.gguf").write_bytes(
        _build_synthetic_gguf_bytes(
            [
                ("general.architecture", "clip"),
                ("general.type", "mmproj"),
                ("clip.has_gen_audio_encoder", True),
                ("clip.audio.spk.block_count", 4),
            ],
            [("a.gen.0.weight", (512, 512)), ("a.spk.0.weight", (192, 192))],
        )
    )
    rec_tts_cln = svc.import_local_gguf(d_tts_cln / "synth_b.gguf")
    assert rec_tts_cln["capability"] == "tts"
    assert rec_tts_cln["reference_policy"]["mode"] == "voice_clone"
    assert rec_tts_cln["reference_policy"]["max_audios"] == 1
    assert rec_tts_cln["reference_policy"]["audio_role"] == "speaker_clone"


def test_minimax_h3_multi_subvariant_repo_companions_and_ref_video_audio_split(tmp_path: Path) -> None:
    """验证 MiniMax-H3 同仓 FL2VA/Ref2VA 双版本并列保留、四件套自动配对、32px/17k+5 网格及参考视频帧目录+音轨拆分。"""
    import cv2
    import numpy as np
    from PIL import Image
    from services.gguf_model_service import resolve_external_diffusion_companions, resolve_model_io_modalities
    from services.local_ai_engine_service import resolve_video_timing

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService.instance(cfg)

    # 1. 未探测广场卡片与同仓混放 fl2va + ref2va 的探测结果：均正确暴露视频+音频参考，且保留两套同量化子变体
    card_io = resolve_model_io_modalities({"repo_id": "ChrisColeTech/minimax-h3-turbo-GGUF", "capability": "video_gen"})
    assert card_io["inputs"] == ["文字", "图片", "视频", "语音"]

    mixed_h3_files = [
        {"path": "split/diffusion_models/minimax_h3_fl2va_turbo_Q3_K_M.gguf", "size": 8 * (1024 ** 3), "sha256": "s1"},
        {"path": "split/diffusion_models/minimax_h3_fl2va_turbo_Q4_K_M.gguf", "size": 10 * (1024 ** 3), "sha256": "s2"},
        {"path": "split/diffusion_models/minimax_h3_fl2va_turbo_Q6_K.gguf", "size": 15 * (1024 ** 3), "sha256": "s3"},
        {"path": "split/diffusion_models/minimax_h3_fl2va_turbo_Q8_0.gguf", "size": 20 * (1024 ** 3), "sha256": "s4"},
        {"path": "split/diffusion_models/minimax_h3_ref2va_turbo_Q4_K_M.gguf", "size": 10 * (1024 ** 3), "sha256": "s5"},
        {"path": "split/diffusion_models/minimax_h3_ref2va_turbo_Q6_K.gguf", "size": 15 * (1024 ** 3), "sha256": "s6"},
    ]
    with patch.object(svc, "_list_remote_repo_files", return_value=("huggingface", mixed_h3_files)):
        inspected = svc.inspect_repo_variants("ChrisColeTech/minimax-h3-turbo-GGUF", source="huggingface")

    assert inspected["io_modalities"]["inputs"] == ["文字", "图片", "视频", "语音"]
    assert inspected["reference_policy"]["mode"] == "ref2va"
    assert inspected["vae"] and "minimax_h3_video_vae" in inspected["vae"]["path"]
    assert inspected["audio_vae"] and "minimax_h3_audio_vae" in inspected["audio_vae"]["path"]
    assert inspected["te"] and "Qwen3VL-4B" in inspected["te"]["path"]
    assert inspected["embeddings_connectors"] and "ClipProj" in inspected["embeddings_connectors"]["path"]

    quants = {v["quant"]: v for v in inspected["variants"]}
    assert "Ref2VA-Q4_K_M" in quants and "FL2VA-Q4_K_M" in quants
    assert quants["Ref2VA-Q4_K_M"]["reference_policy"]["mode"] == "ref2va"
    assert quants["Ref2VA-Q4_K_M"]["reference_policy"]["max_videos"] == 2
    assert quants["FL2VA-Q4_K_M"]["reference_policy"]["mode"] == "first_last_frame"
    assert quants["FL2VA-Q4_K_M"]["reference_policy"]["max_videos"] == 0

    # 2. MiniMax-H3 Ref2VA 命令行生成：自动对齐 32px 分辨率、17k+5 (24fps) 帧数、CFG=1.0、挂载四件套并把参考视频拆为 24fps 帧目录
    comp = resolve_external_diffusion_companions("ChrisColeTech/minimax-h3-turbo-GGUF", "minimax_h3_ref2va_turbo_Q4_K_M.gguf")
    assert set(comp.keys()) >= {"vae", "audio_vae", "te", "llm_vision", "embeddings_connectors"}

    h3_model = tmp_path / "minimax_h3_ref2va_turbo_Q4_K_M.gguf"
    h3_model.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "ltx2")],
            [("video_patch_proj.weight", (96, 5376)), ("audio_patch_proj.weight", (32, 5376))],
        )
    )
    f_vae = tmp_path / "sol_vae.safetensors"
    f_avae = tmp_path / "audio_vae.safetensors"
    f_te = tmp_path / "Qwen3VL-4B-Instruct-Q4_K_M.gguf"
    f_vis = tmp_path / "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf"
    f_conn = tmp_path / "mmh3-4b-ClipProj-v3.1.safetensors"
    for fp in (f_vae, f_avae, f_te, f_vis, f_conn):
        fp.write_bytes(b"WEIGHTS" * 300)

    h3_rec = {
        "id": "ChrisColeTech/minimax-h3-turbo-GGUF:Ref2VA-Q4_K_M",
        "repo_id": "ChrisColeTech/minimax-h3-turbo-GGUF",
        "title": "minimax_h3_ref2va_turbo_Q4_K_M",
        "capability": "video_gen",
        "model_path": str(h3_model),
        "vae_path": str(f_vae),
        "audio_vae_path": str(f_avae),
        "te_path": str(f_te),
        "te_kind": "llm",
        "llm_vision_path": str(f_vis),
        "embeddings_connectors_path": str(f_conn),
    }
    assert resolve_video_timing(h3_rec, video_frames=50) == (56, 24, 2.33)

    ref_img = tmp_path / "char.png"
    Image.new("RGB", (300, 200), (120, 80, 40)).save(ref_img)
    ref_vid = tmp_path / "short_2frames.mp4"
    vw = cv2.VideoWriter(str(ref_vid), cv2.VideoWriter_fourcc(*"mp4v"), 12.0, (100, 80))
    for i in range(2):
        vw.write(np.full((80, 100, 3), 50 + i * 60, dtype=np.uint8))
    vw.release()
    paired_wav = tmp_path / "paired.wav"
    paired_wav.write_bytes(b"RIFF" + b"\x00" * 2048)

    fake_sd = tmp_path / "sd-cli"
    fake_sd.write_bytes(b"BIN")
    captured_cmds: list[list[str]] = []
    ref_vid_frame_counts: list[int] = []

    class _FakeH3Proc:
        def __init__(self, cmd: list[str], **_kw):
            captured_cmds.append(list(cmd))
            if "--ref-video" in cmd:
                rv_dir = Path(cmd[cmd.index("--ref-video") + 1])
                ref_vid_frame_counts.append(len(list(rv_dir.glob("frame_*.png"))))
            out_idx = cmd.index("-o") + 1
            Path(cmd[out_idx]).parent.mkdir(parents=True, exist_ok=True)
            Path(cmd[out_idx]).write_bytes(b"MP4_OUT")
            self.stdin = None
            self.stderr = None
            self.stdout = io.BytesIO(b"1/4\n4/4\n")
            self.pid = 43210

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    with (
        patch.object(eng, "_resolve_engine_binary", return_value=fake_sd),
        patch.object(eng, "_resolve_ffmpeg_tools", return_value=(None, None)),
        patch("services.local_ai_engine_service.extract_reference_video_audio_wav", return_value=paired_wav),
        patch("subprocess.Popen", side_effect=_FakeH3Proc),
    ):
        out_res = eng.generate_video(
            h3_rec,
            "the character from <Picture 1> moves like <Video 1>",
            width=832,
            height=480,
            video_frames=56,
            ref_images=[ref_img],
            ref_videos=[ref_vid],
        )

    assert out_res["width"] == 832 and out_res["height"] == 480
    assert out_res["frames"] == 56 and out_res["fps"] == 24
    cmd_run = captured_cmds[-1]
    assert "--diffusion-fa" in cmd_run
    assert cmd_run[cmd_run.index("--cfg-scale") + 1] == "1.00"
    assert cmd_run[cmd_run.index("--steps") + 1] == "4"
    assert "--vae" in cmd_run and "--audio-vae" in cmd_run
    assert "--llm" in cmd_run and "--llm_vision" in cmd_run and "--embeddings-connectors" in cmd_run
    assert "-r" in cmd_run and "--ref-video" in cmd_run and "--ref-video-audio" in cmd_run
    # 仅 2 帧的极短参考视频已自动补齐至最低 5 帧序列目录
    assert ref_vid_frame_counts == [5]


def test_z_image_companion_size_drift_resilience_and_discrete_vram_ram_scheduling(tmp_path: Path) -> None:
    """验证 Z-Image 配套 VAE 精确字节数与服务端 Content-Range 动态大小核验（根治 ~60% 失败），及独显 VRAM+RAM 分层调度。"""
    import time
    from services.gguf_model_service import (
        GgufModelService,
        evaluate_model_fit_detail,
        resolve_external_diffusion_companions,
    )
    from services.local_ai_engine_service import LocalAiEngineService

    # 1. 验证 Z-Image / FLUX.2-9B / FLUX.1 外部配套组件的精确字节数已全部校准
    z_comp = resolve_external_diffusion_companions("unsloth/Z-Image-Turbo-GGUF")
    assert z_comp["vae"]["size"] == 167656704
    assert z_comp["te"]["size"] == 2497280256
    f2_9b_comp = resolve_external_diffusion_companions("unsloth/flux-2-klein-9b-GGUF")
    assert f2_9b_comp["te"]["size"] == 5027783488
    f1_comp = resolve_external_diffusion_companions("city96/FLUX.1-dev-gguf")
    assert f1_comp["vae"]["size"] == 167656704
    assert f1_comp["te"]["size"] == 2896123072

    # 2. 验证下载器动态信任 HTTP Content-Range / Content-Length 真实总长，且支持 416 已满 .part 自动晋升
    cfg = _TempConfig(tmp_path)
    svc = GgufModelService(cfg.get_data_dir())

    real_main_bytes = b"GGUF" + b"\x01" * 4092  # 4096 B
    real_vae_bytes = b"GGUF" + b"\x02" * 2044   # 2048 B（故意与下方静态预期 2500 B 不一致）
    real_te_bytes = b"GGUF" + b"\x03" * 3068    # 3072 B

    # 预先在 _shared_aux 放入已下载完的 te.gguf.part，模拟上次重试触发 416 Range Not Satisfiable 场景
    shared_dir = svc.models_root / "_shared_aux"
    shared_dir.mkdir(parents=True, exist_ok=True)
    (shared_dir / "te.gguf.part").write_bytes(real_te_bytes)

    class _FakeStreamResp:
        def __init__(self, status_code: int, headers: dict[str, str], body: bytes):
            self.status_code = status_code
            self.headers = headers
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_bytes(self, chunk_size: int = 131072):
            for i in range(0, len(self._body), chunk_size):
                yield self._body[i : i + chunk_size]

    class _FakeHttpClient:
        def __init__(self, headers=None, **_kw):
            self.req_headers = headers or {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, _method: str, url: str):
            if url.endswith("/z-image-Q4_K_M.gguf"):
                return _FakeStreamResp(200, {"Content-Length": str(len(real_main_bytes))}, real_main_bytes)
            if url.endswith("/ae-f16.gguf"):
                # 静态 expected_sz=2500，但服务端真实只有 2048 B（精准复现 Z-Image 60% 失败场景）
                return _FakeStreamResp(
                    206,
                    {
                        "Content-Range": f"bytes 0-{len(real_vae_bytes) - 1}/{len(real_vae_bytes)}",
                        "Content-Length": str(len(real_vae_bytes)),
                    },
                    real_vae_bytes,
                )
            if url.endswith("/te.gguf"):
                # 模拟本地 .part 已达真实总长 3072，请求 bytes=3072- 时服务端返回 416 bytes */3072
                return _FakeStreamResp(
                    416,
                    {"Content-Range": f"bytes */{len(real_te_bytes)}"},
                    b"",
                )
            return _FakeStreamResp(404, {}, b"")

    variant_stub = {
        "quant": "Q4_K_M",
        "total_bytes": 4096 + 2500 + 3600,
        "files": [{"path": "z-image-Q4_K_M.gguf", "size": 4096}],
        "vae": {"repo_id": "wbruna/Z-Image-Turbo-sdcpp-GGUF", "path": "ae-f16.gguf", "size": 2500, "source": "huggingface", "shared": True},
        "te": {"repo_id": "Qwen/Qwen3-4B-GGUF", "path": "te.gguf", "size": 3600, "source": "modelscope", "shared": True},
        "te_kind": "llm",
    }

    with patch("services.gguf_model_service.httpx.Client", _FakeHttpClient):
        task = svc.start_variant_download("unsloth/Z-Image-Turbo-GGUF", variant_stub, capability="image_gen")
        deadline = time.monotonic() + 5.0
        while task.state in ("queued", "downloading") and time.monotonic() < deadline:
            time.sleep(0.02)

    assert task.state == "complete", f"download failed: {task.message}"
    assert (shared_dir / "ae-f16.gguf").read_bytes() == real_vae_bytes
    assert (shared_dir / "te.gguf").read_bytes() == real_te_bytes

    # 3. 验证「64 GB 内存 + 8 GB 独立显存」Windows 机器的双池评估（不再把 16GB 模型误标为纯显存流畅）
    hw_64ram_8vram = {
        "ram_gb": 64.0,
        "avail_ram_gb": 52.0,
        "vram_gb": 8.0,
        "free_vram_gb": 7.1,
        "is_unified_memory": False,
        "gpu_name": "NVIDIA GeForce RTX 4060",
        "device_summary": "NVIDIA GeForce RTX 4060 (8 GB 显存) + 64 GB 内存",
        "fast_budget_gb": 7.2,
        "hybrid_budget_gb": 56.7,
        "recommend_max_file_gb": 5.8,
    }
    fit_small = evaluate_model_fit_detail(int(4.5 * (1024 ** 3)), hw_64ram_8vram, capability="chat")
    assert fit_small["tone"] == "ok" and fit_small["label"] == "本机流畅"

    fit_hybrid_llm = evaluate_model_fit_detail(int(14.0 * (1024 ** 3)), hw_64ram_8vram, capability="chat")
    assert fit_hybrid_llm["tone"] == "warn" and fit_hybrid_llm["label"] == "显存+内存混合"

    fit_offload_sd = evaluate_model_fit_detail(int(10.0 * (1024 ** 3)), hw_64ram_8vram, capability="image_gen")
    assert fit_offload_sd["tone"] == "warn" and fit_offload_sd["label"] == "显存+内存卸载"

    fit_oom_sd = evaluate_model_fit_detail(int(22.0 * (1024 ** 3)), hw_64ram_8vram, capability="video_gen")
    assert fit_oom_sd["tone"] == "error" and fit_oom_sd["label"] == "显存不足"

    # 4. 验证 Llama -ngl auto 与 SD 显存不足自动启用 --offload-to-cpu
    eng = LocalAiEngineService(cfg)
    cfg.set_config_value("gpu_acceleration", True)
    pol_auto = eng.resolve_compute_policy()
    assert pol_auto["ngl_cli"] == "auto" and pol_auto["effective_ngl"] == 999

    eng.save_global_launch_params({"device_mode": "gpu", "n_gpu_layers": -1})
    pol_force_gpu = eng.resolve_compute_policy()
    assert pol_force_gpu["ngl_cli"] == "999"

    big_sd_rec = {"size_bytes": int(9.5 * (1024 ** 3))}
    with patch("services.gguf_model_service.detect_hardware_budget", return_value=hw_64ram_8vram):
        off_8g = eng._resolve_sd_vram_offload_flags(big_sd_rec, pol_auto, width=1024, height=1024)
    assert "--offload-to-cpu" in off_8g and "--vae-tiling" in off_8g

    hw_24vram = dict(hw_64ram_8vram, vram_gb=24.0, free_vram_gb=22.0, fast_budget_gb=21.6)
    with patch("services.gguf_model_service.detect_hardware_budget", return_value=hw_24vram):
        off_24g = eng._resolve_sd_vram_offload_flags(big_sd_rec, pol_auto, width=1024, height=1024)
    assert off_24g == []


def test_adaptive_and_unsupported_resolution_alignment_and_exact_edit_restoration(tmp_path: Path) -> None:
    """验证改图 1:1 保持原图非常规像素尺寸、64px/32px/16px 潜空间网格自动对齐、极端长宽比无损反裁切、运行时分辨率报错自愈与视频跟随目标比例。"""
    import io
    import cv2
    import numpy as np
    from PIL import Image
    from services.local_ai_engine_service import (
        LocalAiEngineService,
        resolve_adaptive_media_dimensions,
    )

    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService(cfg)
    fake_sd = tmp_path / "sd-cli"
    fake_sd.write_bytes(b"SD_BIN")

    dit_model = tmp_path / "flux-3-image-klein-Q4_K_M.gguf"
    dit_model.write_bytes(b"FAKE_DIT")
    unet_model = tmp_path / "sd-turbo-f16.gguf"
    unet_model.write_bytes(b"FAKE_UNET")

    dit_rec = {
        "id": "local:flux3-edit",
        "title": "flux-3-image-klein",
        "capability": "image_gen",
        "model_path": str(dit_model),
        "gguf_meta": {"architecture": "flux", "diffusion_layout": "bundled", "tensor_family": "flux_edit", "has_ref_image_tensors": True},
        "size_bytes": 1024,
    }
    unet_rec = {
        "id": "local:sd-turbo",
        "title": "SD-Turbo",
        "capability": "image_gen",
        "model_path": str(unet_model),
        "gguf_meta": {"architecture": "sd1", "diffusion_layout": "bundled"},
        "size_bytes": 1024,
    }

    # 1. 奇数非常规尺寸图片 (950 × 633) 改图：内部对齐 16px (944 × 640)，最终输出无损还原为 950 × 633
    odd_img = tmp_path / "odd_photo.png"
    Image.new("RGB", (950, 633), (40, 120, 200)).save(odd_img)

    # 2. 极端超宽横幅 (1800 × 180, 10:1 > 4:1)：内部边缘延展 letterbox 至 4:1 安全包络，输出精确反裁切还原回 1800 × 180
    banner_img = tmp_path / "banner.png"
    Image.new("RGB", (1800, 180), (200, 80, 40)).save(banner_img)

    seen_sd_wh: list[tuple[int, int]] = []

    class _FakeImgGenProc:
        def __init__(self, cmd: list[str], **_kw):
            w_arg = int(cmd[cmd.index("-W") + 1])
            h_arg = int(cmd[cmd.index("-H") + 1])
            seen_sd_wh.append((w_arg, h_arg))
            out_p = Path(cmd[cmd.index("-o") + 1])
            # 模拟某个仅支持固定 512x512 方图的 UNet checkpoint 拒绝 768x512，触发运行时自动回退至 512x512 letterbox 重试
            if "sd-turbo" in cmd[cmd.index("-m") + 1] and (w_arg, h_arg) != (512, 512):
                self.stdout = io.BytesIO(b"[E] ggml_concat: tensors can't be concatenated (shape mismatch)\n")
                self._rc = 1
            else:
                Image.new("RGB", (w_arg, h_arg), (90, 180, 120)).save(out_p, format="PNG")
                self.stdout = io.BytesIO(b"1/4\n4/4\n")
                self._rc = 0
            self.stdin = None
            self.stderr = None
            self.pid = 77889

        def poll(self):
            return self._rc

        def wait(self, timeout=None):
            return self._rc

    with (
        patch.object(eng, "_resolve_engine_binary", return_value=fake_sd),
        patch("services.local_ai_engine_service.subprocess.Popen", side_effect=_FakeImgGenProc),
    ):
        res_odd = eng.generate_image(dit_rec, "remove red circle object", width=0, height=0, ref_images=[odd_img])
        assert (res_odd["width"], res_odd["height"]) == (950, 633)
        with Image.open(res_odd["image_path"]) as im_odd_out:
            assert im_odd_out.size == (950, 633)
        assert seen_sd_wh[-1][0] % 16 == 0 and seen_sd_wh[-1][1] % 16 == 0

        res_banner = eng.generate_image(dit_rec, "polish logo", width=0, height=0, ref_images=[banner_img])
        assert (res_banner["width"], res_banner["height"]) == (1800, 180)
        with Image.open(res_banner["image_path"]) as im_ban_out:
            assert im_ban_out.size == (1800, 180)
        # 内部宽高比已被安全钳制在 <= 4:1
        bw_in, bh_in = seen_sd_wh[-1]
        assert bw_in <= bh_in * 4

        # 3. 验证 UNet 64px 网格对齐 (768x512) + 遇到仅支持 512x512 的模型时自动 letterbox 回退 512x512 并反裁切精准还原 950x633
        seen_sd_wh.clear()
        res_unet_fb = eng.generate_image(unet_rec, "watercolor style", width=0, height=0, init_image=odd_img)
        assert seen_sd_wh == [(768, 512), (512, 512)]
        assert (res_unet_fb["width"], res_unet_fb["height"]) == (950, 633)
        with Image.open(res_unet_fb["image_path"]) as im_fb_out:
            assert im_fb_out.size == (950, 633)

        # 3b. 回归测试：通过任务队列执行「跟随原图」(width=0, height=0) 时不得被 `or 768` 吞掉，输出必须精确还原 950x633
        from services._local_ai_engine.gen_queue_service import GenQueueTask, LocalAiGenQueueService

        q_svc = LocalAiGenQueueService(cfg, eng)
        seen_sd_wh.clear()
        q_task = GenQueueTask(
            id="q_auto_img",
            kind="image_gen",
            session_id="sess_auto",
            model_id=str(dit_rec["id"]),
            model_title=str(dit_rec["title"]),
            prompt="keep original size",
            params={
                "width": 0,
                "height": 0,
                "steps": 4,
                "strength": 0.72,
                "output_format": "png",
                "ref_images": [str(odd_img)],
            },
        )
        with (
            patch.object(eng, "is_engine_installed", return_value=True),
            patch("services.gguf_model_service.GgufModelService.get_installed_model", return_value=dit_rec),
        ):
            q_res = q_svc._default_run_task(q_task, threading.Event(), lambda r, m: None)
        with Image.open(q_res["output_path"]) as im_q_out:
            assert im_q_out.size == (950, 633)
        assert seen_sd_wh[-1][0] % 16 == 0 and seen_sd_wh[-1][1] % 16 == 0

    # 4. 验证视频生成自适应跟随 9:16 竖屏参考图/参考视频比例（MiniMax-H3 自动对齐 32px 网格）
    portrait_ref = tmp_path / "portrait_char.png"
    Image.new("RGB", (720, 1280), (60, 80, 110)).save(portrait_ref)
    h3_vid_rec = {
        "id": "ChrisColeTech/minimax-h3-turbo-GGUF:FL2VA-Q4_K_M",
        "title": "minimax_h3_fl2va",
        "capability": "video_gen",
        "gguf_meta": {"architecture": "ltx2", "tensor_family": "minimax_h3_av"},
    }
    vw_h3, vh_h3, _ = resolve_adaptive_media_dimensions(
        capability="video_gen",
        model_record=h3_vid_rec,
        init_image=portrait_ref,
    )
    assert vh_h3 > vw_h3  # 严格保持 9:16 竖屏构图而非横屏
    assert vw_h3 % 32 == 0 and vh_h3 % 32 == 0

    # 严格原尺寸模式
    vw_strict, vh_strict, _ = resolve_adaptive_media_dimensions(
        capability="video_gen",
        model_record=h3_vid_rec,
        init_image=portrait_ref,
        strict_source_size=True,
    )
    assert (vw_strict, vh_strict) == (704, 1280)

    # 5. 验证 UI 分辨率/时长下拉框：无参考素材时仅显示明确固定预设；挂载参考素材后动态插入「跟随原图/参考」但不强行覆盖用户已选参数；参数可持久化且重绘强度下拉常驻防跳动
    from views.ai.local_ai_view import LocalAiView

    page = _fake_page()
    view = LocalAiView(page, cfg)
    assert view.aspect_dropdown.value == "768x768"
    assert "auto" not in [o.key for o in view.aspect_dropdown.options]
    assert view.video_aspect_dropdown.value == "480x272"
    assert not ({"auto", "match_source"} & {o.key for o in view.video_aspect_dropdown.options})
    assert view.video_frames_dropdown.value == "1.0"
    assert "auto" not in [o.key for o in view.video_frames_dropdown.options]

    # 支持重绘幅度的单底图模型：无图时可见但禁用（防止工具栏横向跳动），挂图后启用
    z_ui_rec = {"id": "m_zimg_ui", "repo_id": "wbruna/Z-Image-Turbo-sdcpp-GGUF", "title": "Z-Image-Turbo", "capability": "image_gen"}
    with patch.object(view, "_active_model_record", return_value=z_ui_rec):
        view._sync_composer_for_capability()
        assert view.img_strength_dropdown.visible is True
        assert view.img_strength_dropdown.disabled is True

        # 用户在纯文生图模式下手动选择 1024x1024
        view.aspect_dropdown.value = "1024x1024"
        view._on_img_resolution_change(None)
        assert view._saved_t2i_res == "1024x1024"

        # 挂载 950x633 参考图：动态插入「跟随原图 (950 × 633)」，但保留用户已选 1024x1024 不强行重置
        view._pending_ref_images = [str(odd_img)]
        view._render_attachments_bar()
        assert view.aspect_dropdown.options[0].key == "auto"
        assert "950 × 633" in str(view.aspect_dropdown.options[0].text)
        assert view.aspect_dropdown.value == "1024x1024"
        assert "1024×1024" in str(view.img_ref_hint_txt.value)
        assert view.img_strength_dropdown.visible is True
        assert view.img_strength_dropdown.disabled is False

        # 用户主动切换为「跟随原图」后，移除参考图自动移除该选项并恢复 1024x1024
        view.aspect_dropdown.value = "auto"
        view._on_img_resolution_change(None)
        assert "950×633" in str(view.img_ref_hint_txt.value)
        view._remove_attachment("ref_img", str(odd_img))
        assert "auto" not in [o.key for o in view.aspect_dropdown.options]
        assert view.aspect_dropdown.value == "1024x1024"
        assert view.img_strength_dropdown.visible is True
        assert view.img_strength_dropdown.disabled is True

    # 视频模式：用户先选 640x368 与 3.0 秒，再挂载参考视频，验证仅动态开放跟随选项且不覆盖已选参数
    view.video_aspect_dropdown.value = "640x368"
    view._on_vid_resolution_change(None)
    view.video_frames_dropdown.value = "3.0"
    view._on_video_duration_change(None)

    sample_vid = tmp_path / "ref_clip.mp4"
    vw_writer = cv2.VideoWriter(str(sample_vid), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (720, 1280))
    for _ in range(12):
        vw_writer.write(np.zeros((1280, 720, 3), dtype=np.uint8))
    vw_writer.release()

    view._pending_ref_videos = [str(sample_vid)]
    view._render_attachments_bar()
    vid_opt_keys = [o.key for o in view.video_aspect_dropdown.options]
    assert vid_opt_keys[:2] == ["auto", "match_source"]
    assert view.video_aspect_dropdown.value == "640x368"
    assert view.video_frames_dropdown.options[0].key == "auto"
    assert view.video_frames_dropdown.value == "3.0"

    view.video_aspect_dropdown.value = "auto"
    view._on_vid_resolution_change(None)
    view.video_frames_dropdown.value = "auto"
    view._on_video_duration_change(None)
    view._remove_attachment("ref_vid", str(sample_vid))
    assert not ({"auto", "match_source"} & {o.key for o in view.video_aspect_dropdown.options})
    assert view.video_aspect_dropdown.value == "640x368"
    assert "auto" not in [o.key for o in view.video_frames_dropdown.options]
    assert view.video_frames_dropdown.value == "3.0"

    # 6. 验证自定义与常规参数均持久化至 config_service，重建视图后自动恢复
    view.aspect_dropdown.value = "custom"
    view._on_img_resolution_change(None)
    view.img_custom_w_tf.value = "1216"
    view.img_custom_h_tf.value = "832"
    view._on_img_custom_dim_commit()
    view.steps_dropdown.value = "custom"
    view._on_img_steps_change(None)
    view.img_custom_steps_tf.value = "30"
    view._on_img_custom_steps_commit()
    view.img_strength_dropdown.value = "0.65"
    view._on_img_strength_change(None)
    view.img_format_dropdown.value = "webp"
    view._on_img_format_change(None)

    view.video_aspect_dropdown.value = "custom"
    view._on_vid_resolution_change(None)
    view.vid_custom_w_tf.value = "960"
    view.vid_custom_h_tf.value = "544"
    view._on_vid_custom_dim_commit()
    view.video_frames_dropdown.value = "custom"
    view._on_video_duration_change(None)
    view.video_custom_sec_tf.value = "3.5"
    view._on_vid_custom_sec_commit()
    view.video_steps_dropdown.value = "25"
    view._on_video_steps_change(None)
    view.video_format_dropdown.value = "mov"
    view._on_video_format_change(None)

    view2 = LocalAiView(page, cfg)
    assert view2.aspect_dropdown.value == "custom"
    assert view2.img_custom_w_tf.value == "1216" and view2.img_custom_w_tf.visible is True
    assert view2.img_custom_h_tf.value == "832" and view2.img_custom_h_tf.visible is True
    assert view2.steps_dropdown.value == "custom"
    assert view2.img_custom_steps_tf.value == "30" and view2.img_custom_steps_tf.visible is True
    assert view2.img_strength_dropdown.value == "0.65"
    assert view2.img_format_dropdown.value == "webp"
    assert view2.video_aspect_dropdown.value == "custom"
    assert view2.vid_custom_w_tf.value == "960" and view2.vid_custom_w_tf.visible is True
    assert view2.vid_custom_h_tf.value == "544" and view2.vid_custom_h_tf.visible is True
    assert view2.video_frames_dropdown.value == "custom"
    assert view2.video_custom_sec_tf.value == "3.5" and view2.video_custom_sec_tf.visible is True
    assert view2.video_steps_dropdown.value == "25"
    assert view2.video_format_dropdown.value == "mov"
    assert _walk_layout_violations(view) == []
    assert _walk_layout_violations(view2) == []


def test_studio_paste_image_tool_validation_tps_footer_intrinsic_bubble_and_autoscroll(tmp_path: Path) -> None:
    """回归覆盖 5 项体验与稳定性修复：
    1. 输入框原生粘贴图片/TIFF 转 PNG 与对话区 Cmd+V/Ctrl+V 粘贴截图（不拦截普通文本粘贴）；
    2. image.enhance 等内置工具缺失 input_path 时秒级报错（杜绝 NoneType.read），且小模型/看图问答不误调工具、显式工具指令自动注入附件路径；
    3. AI 对话下方持久显示单行 tokens/s 吐字速度与耗时；
    4. AI 消息气泡左对齐自适应实际内容宽度（无 STRETCH / expand 撑满），且通过全量 Flutter 布局审计；
    5. 发送消息与完成回复自动滚底，手动上滑阅读暂停跟随、再次发送强制滚底。
    """
    import io
    import json as _json
    from types import SimpleNamespace
    from unittest.mock import patch
    from PIL import Image
    import flet as ft

    from mcp_server.handlers import call_handler
    from mcp_server.helpers import resolve_input
    from services.gguf_model_service import GgufModelService
    from services.local_ai_agent_harness import AGENT_CORE_TOOLS, LocalAgentHarness, ensure_builtin_mtools_handlers
    from services.local_ai_engine_service import LocalAiEngineService
    from services.platform_productivity_service import ClipboardHistoryService
    from views.ai.local_ai_view import LocalAiView

    GgufModelService._instance = None
    LocalAiEngineService._instance = None
    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService.instance(cfg)
    ensure_builtin_mtools_handlers(cfg)

    # ── 1. 内置工具空路径防护（杜绝 'NoneType' object has no attribute 'read'） ──
    with pytest.raises(ValueError, match="缺少必填参数 input_path"):
        resolve_input("")

    raw_enhance_err = _json.loads(call_handler("mtools_image", action="enhance", input_path=""))
    assert raw_enhance_err["ok"] is False
    assert "缺少必填参数 input_path" in raw_enhance_err["error"]
    assert "NoneType" not in raw_enhance_err["error"]

    harness = LocalAgentHarness(eng, cfg)
    sample_img = tmp_path / "genshin.png"
    Image.new("RGB", (64, 64), (80, 130, 220)).save(sample_img, format="PNG")
    invoke_err = harness._exec_mtools_invoke(
        {"tool_id": "image.enhance", "params": {}},
        {"images": [], "videos": [], "audios": [], "files": []},
        attached_files=[str(sample_img)],
    )
    assert invoke_err["ok"] is False
    assert "缺少必填参数 input_path" in invoke_err["error"]
    assert invoke_err["available_attached_files"] == [str(sample_img)]

    # ── 2. Qwen3.5-0.8B / 视觉问答工具门控 vs 显式工具请求附件路径注入 ──
    qwen_08b_rec = {
        "id": "Qwen/Qwen3.5-0.8B-GGUF:Q8_0",
        "title": "Qwen3.5-0.8B",
        "repo_id": "Qwen/Qwen3.5-0.8B-GGUF",
        "capability": "vision",
        "quant": "Q8_0",
        "model_path": str(tmp_path / "qwen08b.gguf"),
        "mmproj_path": str(tmp_path / "mmproj.gguf"),
        "size_bytes": 900_000_000,
        "managed": True,
    }
    Path(qwen_08b_rec["model_path"]).write_bytes(b"GGUF")
    Path(qwen_08b_rec["mmproj_path"]).write_bytes(b"MMPROJ")
    svc._save_installed_raw([qwen_08b_rec])

    captured_calls: list[dict] = []

    def _fake_stream(msgs, **kwargs):
        captured_calls.append({"msgs": msgs, "tools": kwargs.get("tools")})
        return {
            "thinking": "",
            "answer": "你好！这是来自游戏《原神》的插画作品。",
            "tool_calls": [],
            "svg_code": "",
            "ttft_ms": 220.0,
            "tps": 48.5,
            "tokens": 64,
        }

    with (
        patch.object(eng, "_loaded_model", qwen_08b_rec),
        patch.object(eng, "stream_chat_completion", side_effect=_fake_stream),
    ):
        # 2a. 纯看图问答：不挂载工具 Schema，杜绝 0.8B 误搜「原神」或误调 image.enhance
        vqa_res = harness.run_turn(
            [{"role": "user", "content": "这是什么游戏的插画？", "images": [str(sample_img)]}],
            session_id="s_vqa",
        )
        assert "原神" in vqa_res["answer"]
        assert captured_calls[-1]["tools"] is None
        assert vqa_res["agent_steps"] == []

        # 2b. 用户显式要求抠图/高清放大：自动开放 AGENT_CORE_TOOLS 并在系统提示中注入附件真实路径
        act_res = harness.run_turn(
            [{"role": "user", "content": "帮我把这张图片高清放大 2 倍", "images": [str(sample_img)]}],
            session_id="s_act",
        )
        assert act_res["tps"] == 48.5
        assert captured_calls[-1]["tools"] == AGENT_CORE_TOOLS
        sys_txt = str(captured_calls[-1]["msgs"][0]["content"])
        # 附件列表按 JSON 序列化，Windows 路径中的反斜杠会转义。
        assert _json.dumps(str(sample_img), ensure_ascii=False) in sys_txt

    # ── 3. 输入框粘贴图片（含 TIFF 自动转 PNG + Finder 文件名残留清理）与全局 Cmd+V 粘贴 ──
    page = _fake_page()
    view = LocalAiView(page, cfg)
    assert view.prompt_input.on_paste_files is not None
    assert "粘贴" in (view.prompt_input.hint_text or "")

    tiff_buf = io.BytesIO()
    Image.new("RGBA", (48, 36), (255, 120, 60, 255)).save(tiff_buf, format="TIFF")
    view.prompt_input.value = "screenshot.tiff"
    fake_paste_ev = SimpleNamespace(
        files=[SimpleNamespace(name="screenshot.tiff", mime_type="image/tiff", bytes=tiff_buf.getvalue())]
    )
    view._on_prompt_paste_files(fake_paste_ev)
    assert len(view._pending_images) == 1
    assert Path(view._pending_images[0]).suffix.lower() == ".png"
    assert Path(view._pending_images[0]).is_file()
    assert view.prompt_input.value == ""  # 自动清理 Finder 同步写入的纯文件名

    # 0.45s 内同一次按键触发的键盘回调自动去重
    with patch.object(
        ClipboardHistoryService,
        "read_system_clipboard_payload",
        return_value={"kind": "image", "image": Image.new("RGB", (32, 32), (10, 20, 30))},
    ):
        dup_handled = view.handle_key_event(
            SimpleNamespace(key="V", meta=True, ctrl=False, shift=False, alt=False)
        )
        assert dup_handled is False
        assert len(view._pending_images) == 1

        # 超过去重窗口后在对话面板按 Cmd+V 直接粘贴系统剪贴板截图
        view._last_clipboard_paste_ts = 0.0
        ok_handled = view.handle_key_event(
            SimpleNamespace(key="V", meta=True, ctrl=False, shift=False, alt=False)
        )
        assert ok_handled is True
        assert len(view._pending_images) == 2

    # 普通文本剪贴板绝不拦截，保证原生文字粘贴正常
    view._last_clipboard_paste_ts = 0.0
    with (
        patch.object(view, "_extract_system_clipboard_files_or_image", return_value=([], [], "")),
    ):
        assert view.handle_key_event(SimpleNamespace(key="V", meta=True, ctrl=False, shift=False, alt=False)) is False

    # ── 4. AI 消息气泡自适应宽度 + 对话下方持久单行 tokens/s 吐字速度 ──
    ai_msg = {
        "role": "assistant",
        "model": "Qwen3.5-0.8B",
        "thinking": "先观察角色服饰与画风",
        "content": "你好！这是来自《原神》的插画。",
        "tps": 46.8,
        "tokens": 182,
        "ttft_ms": 240.0,
        "elapsed_s": 4.1,
        "agent_steps": [{"step": 1, "tool": "mtools_search", "label": "检索内置工具", "status": "ok", "detail": "匹配到 2 项", "elapsed_s": 0.02}],
    }
    footer_str = view._format_ai_footer_metrics(ai_msg)
    assert footer_str == "46.8 tokens/s · 182 tokens · 首字 0.24s · 用时 4.1s"

    bubble = view._build_message_bubble(ai_msg)
    assert isinstance(bubble, ft.Container)
    assert bubble.alignment == ft.Alignment.CENTER_LEFT
    stack_col = bubble.content
    assert isinstance(stack_col, ft.Column)
    card_ctrl = stack_col.controls[0]
    assert card_ctrl.content.horizontal_alignment != ft.CrossAxisAlignment.STRETCH
    # 顶栏不再塞入 expand=True 空白撑满整行
    header_row = card_ctrl.content.controls[0]
    assert header_row.tight is True
    assert not any(getattr(c, "expand", None) for c in header_row.controls)
    # 气泡正下方单行小字持久显示 tokens/s
    footer_container = stack_col.controls[1]
    footer_texts = [c.value for c in footer_container.content.controls if isinstance(c, ft.Text)]
    assert footer_texts == ["46.8 tokens/s · 182 tokens · 首字 0.24s · 用时 4.1s"]
    assert _walk_layout_violations(bubble) == []

    # ── 5. 发送消息与滚动跟随到底部 ──
    view._on_messages_scroll(SimpleNamespace(pixels=500.0, max_scroll_extent=520.0))
    assert view._follow_chat_bottom is True
    # 模拟用户手动向上大幅滚动阅读历史消息：暂停自动拉回底部
    view._on_messages_scroll(SimpleNamespace(pixels=180.0, max_scroll_extent=520.0))
    assert view._follow_chat_bottom is False

    # 发送新消息时强制恢复跟随并调用 run_task 执行滚底
    page.run_task.reset_mock()
    view.messages_col.visible = True
    view._scroll_messages_to_bottom(animate=True, settle=True, force=True)
    assert view._follow_chat_bottom is True
    assert page.run_task.called
    assert page.run_task.call_args[0][0] == view._async_scroll_messages_to_bottom


def test_minimax_h3_audio_vae_vs_video_vae_disambiguation_and_h3_image_companions(tmp_path: Path) -> None:
    """回归覆盖 MiniMax-H3 视频与生图配套组件配对及自愈：
    1. 仓库内 audio_vae 按字母序排在 video_vae 前面时，严格将 audio_vae 归入 best_audio_vae、video_vae 归入 best_vae；
    2. GGUF 头 general.architecture='pig' 的主扩散模型识别为 standalone_dit (非 aux_role='vae')，audio_vae 识别为 aux_role='audio_vae'；
    3. GGUF 头 general.architecture='hyvid' 但含 adaln_t_table 的 MiniMax-H3-Image 识别为 image_gen (minimax_h3_image)，配对 minimax_h3_image_vae_fp16.safetensors 与 ClipProj，生图命令行自动挂载 --embeddings-connectors 与 6-step PDD 参数；
    4. 历史已安装记录中误将 audio_vae 绑入 vae_path 时自动纠偏清空 vae_path 并保留 audio_vae_path，供按需补齐真实视觉 VAE。
    """
    from unittest.mock import patch
    from PIL import Image

    from services.gguf_model_service import (
        GgufModelService,
        inspect_gguf_file,
        resolve_dynamic_capability,
        resolve_external_diffusion_companions,
    )
    from services.local_ai_engine_service import LocalAiEngineService

    GgufModelService._instance = None
    LocalAiEngineService._instance = None
    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)
    eng = LocalAiEngineService.instance(cfg)

    # 1. gguf-org/minimax-h3-gguf 字母序测试：audio_vae 在前，video_vae 在后
    gguf_org_files = [
        {"path": "minimax_h3_audio_vae_fp32-f16.gguf", "size": 302_904_896, "sha256": "s_avae"},
        {"path": "minimax_h3_ref2va_pruned-nvfp4.gguf", "size": 11_378_731_232, "sha256": "s_dit"},
        {"path": "minimax_h3_video_vae_fp16-f16.gguf", "size": 5_207_785_056, "sha256": "s_vvae"},
    ]
    with patch.object(svc, "_list_remote_repo_files", return_value=("modelscope", gguf_org_files)):
        inspected = svc.inspect_repo_variants("gguf-org/minimax-h3-gguf", source="modelscope")

    assert inspected["capability"] == "video_gen"
    assert len(inspected["variants"]) == 1
    assert inspected["variants"][0]["quant"] == "NVFP4"
    assert inspected["vae"]["path"] == "minimax_h3_video_vae_fp16-f16.gguf"
    assert inspected["audio_vae"]["path"] == "minimax_h3_audio_vae_fp32-f16.gguf"

    # 2. GGUF 二进制头：pig DiT vs pig Audio VAE vs hyvid MiniMax-H3-Image
    pig_dit = tmp_path / "minimax_h3_ref2va_pruned-nvfp4.gguf"
    pig_dit.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "pig")],
            [("video_patch_proj.weight", (96, 5376)), ("audio_patch_proj.weight", (32, 5376))],
        )
    )
    m_dit = inspect_gguf_file(pig_dit)
    assert m_dit["diffusion_layout"] == "standalone_dit"
    assert m_dit["aux_role"] == ""
    assert m_dit["tensor_family"] == "minimax_h3_av"

    pig_avae = tmp_path / "minimax_h3_audio_vae_fp32-f16.gguf"
    pig_avae.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "pig")],
            [("decoder.conv_in.weight", (128, 64))],
        )
    )
    m_avae = inspect_gguf_file(pig_avae)
    assert m_avae["aux_role"] == "audio_vae"

    h3_img_gguf = tmp_path / "custom_renamed_h3_img.gguf"
    h3_img_gguf.write_bytes(
        _build_synthetic_gguf_bytes(
            [("general.architecture", "hyvid")],
            [("adaln_t_table", (8, 1025)), ("blocks.0.adaln_proj.linear.weight", (8, 96768))],
        )
    )
    m_h3_img = inspect_gguf_file(h3_img_gguf)
    assert m_h3_img["tensor_family"] == "minimax_h3_image"
    assert m_h3_img["diffusion_layout"] == "standalone_dit"
    assert resolve_dynamic_capability("local/custom_renamed_h3_img", main_meta=m_h3_img) == "image_gen"

    # 3. 历史已安装记录自愈：vae_path 误指 audio_vae 时自动移至 audio_vae_path 并置空 vae_path
    svc._save_installed_raw([
        {
            "id": "gguf-org/minimax-h3-gguf:GGUF",
            "title": "minimax-h3-gguf (GGUF)",
            "repo_id": "gguf-org/minimax-h3-gguf",
            "source": "modelscope",
            "capability": "video_gen",
            "quant": "GGUF",
            "model_path": str(pig_dit),
            "shard_paths": [str(pig_dit)],
            "vae_path": str(pig_avae),
            "audio_vae_path": "",
            "gguf_meta": {"architecture": "pig", "diffusion_layout": "vae"},
            "size_bytes": 1024,
            "managed": True,
        }
    ])
    healed_list = svc.list_installed_models()
    assert len(healed_list) == 1
    assert healed_list[0]["vae_path"] == ""
    assert healed_list[0]["audio_vae_path"] == str(pig_avae)
    assert healed_list[0]["gguf_meta"]["diffusion_layout"] == "standalone_dit"

    # 4. MiniMax-H3-Image 配套组件与生图 CLI 参数（--embeddings-connectors + --sigmas minimax-h3-image + 6步 + CFG 1.0）
    h3_img_comp = resolve_external_diffusion_companions("unsloth/MiniMax-H3-Image-GGUF", "minimax_h3_image_pruned-Q3_K_M.gguf")
    assert h3_img_comp["vae"]["path"] == "vae/minimax_h3_image_vae_fp16.safetensors"
    assert h3_img_comp["embeddings_connectors"]["path"] == "mmh3-4b-ClipProj-v3.1.safetensors"

    f_img_vae = tmp_path / "minimax_h3_image_vae_fp16.safetensors"
    f_te = tmp_path / "Qwen3VL-4B-Instruct-Q4_K_M.gguf"
    f_conn = tmp_path / "mmh3-4b-ClipProj-v3.1.safetensors"
    for fp in (f_img_vae, f_te, f_conn):
        fp.write_bytes(b"W" * 2048)

    fake_sd = tmp_path / "sd-cli"
    fake_sd.write_bytes(b"#!/bin/sh\n")
    captured_cmds: list[list[str]] = []

    import io

    class _FakeH3ImgProc:
        def __init__(self, cmd: list[str], **_kw):
            captured_cmds.append(list(cmd))
            out_idx = cmd.index("-o") + 1
            Path(cmd[out_idx]).parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (512, 512), (90, 140, 220)).save(cmd[out_idx])
            self.stdin = None
            self.stderr = None
            self.stdout = io.BytesIO(b"1/6\n6/6\n")
            self.returncode = 0
            self.pid = 54321

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    h3_img_rec = {
        "id": "unsloth/MiniMax-H3-Image-GGUF:Q3_K_M",
        "repo_id": "unsloth/MiniMax-H3-Image-GGUF",
        "title": "MiniMax-H3-Image-GGUF (Q3_K_M)",
        "capability": "image_gen",
        "model_path": str(h3_img_gguf),
        "vae_path": str(f_img_vae),
        "te_path": str(f_te),
        "te_kind": "llm",
        "embeddings_connectors_path": str(f_conn),
        "size_bytes": 2048,
    }
    with (
        patch.object(eng, "_resolve_engine_binary", return_value=fake_sd),
        patch("subprocess.Popen", side_effect=_FakeH3ImgProc),
    ):
        res_img = eng.generate_image(h3_img_rec, "golden sunset ocean", width=512, height=512, steps=8)

    assert Path(res_img["image_path"]).is_file()
    cmd_ran = captured_cmds[-1]
    assert "--diffusion-model" in cmd_ran
    assert "--embeddings-connectors" in cmd_ran
    assert cmd_ran[cmd_ran.index("--embeddings-connectors") + 1] == str(f_conn)
    assert cmd_ran[cmd_ran.index("--vae") + 1] == str(f_img_vae)
    assert cmd_ran[cmd_ran.index("--steps") + 1] == "6"
    assert cmd_ran[cmd_ran.index("--cfg-scale") + 1] == "1.00"
    assert "--sigmas" in cmd_ran and cmd_ran[cmd_ran.index("--sigmas") + 1] == "minimax-h3-image"


def test_qwen_image_21_and_10_companions_detection_and_turbo_cli(tmp_path: Path) -> None:
    """回归：Qwen-Image-2.1-Turbo 生图报 "a checkpoint or text encoder path is required"——
    未配对文本编码器与 VAE。2.1 需 Qwen3-VL-8B + qwen_image_2.1 VAE，1.0 需 Qwen2.5-VL-7B + qwen_image VAE；
    2.1 Turbo 需挂载 --sigmas qwen-image-2.1-turbo 且 CFG 1.0。"""
    import io
    from unittest.mock import patch
    from PIL import Image

    from services.gguf_model_service import (
        GgufModelService,
        inspect_gguf_file,
        resolve_external_diffusion_companions,
    )
    from services.local_ai_engine_service import LocalAiEngineService

    GgufModelService._instance = None
    LocalAiEngineService._instance = None
    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService.instance(cfg)

    # 1. leejet 转换的 2.1 GGUF 头部没有 general.architecture，靠门控 MLP 张量识别
    leejet_21 = tmp_path / "renamed_model.gguf"
    leejet_21.write_bytes(_build_synthetic_gguf_bytes(
        [],
        [("img_in.weight", (64, 3072)), ("transformer_blocks.0.img_mlp.gate_up.weight", (3072, 16384))],
    ))
    m21 = inspect_gguf_file(leejet_21)
    assert m21["tensor_family"] == "qwen_image" and m21["qwen_image_v21"] is True

    q10 = tmp_path / "Qwen_Image-Q2_K.gguf"
    q10.write_bytes(_build_synthetic_gguf_bytes(
        [("general.architecture", "qwen_image")],
        [("img_in.weight", (64, 3072)), ("transformer_blocks.0.img_mlp.net.0.proj.weight", (3072, 12288))],
    ))
    m10 = inspect_gguf_file(q10)
    assert m10["tensor_family"] == "qwen_image" and m10["qwen_image_v21"] is False

    # 2. 配套组件：按名称或张量签名区分 2.1 / 1.0
    c21 = resolve_external_diffusion_companions("unsloth/Qwen-Image-2.1-Turbo-GGUF", "qwen-image-2.1-turbo-Q4_K_M.gguf")
    assert c21["te"]["path"] == "Qwen3VL-8B-Instruct-Q4_K_M.gguf"
    assert c21["vae"]["path"] == "vae/qwen_image_2.1_vae_bf16.safetensors"
    assert c21["te_kind"] == "llm"
    c21_sig = resolve_external_diffusion_companions("local/x", "renamed_model.gguf", tensor_family="qwen_image", qwen_image_v21=True)
    assert c21_sig["te"]["path"] == "Qwen3VL-8B-Instruct-Q4_K_M.gguf"
    c10 = resolve_external_diffusion_companions("QuantStack/Qwen-Image-GGUF", "Qwen_Image-Q4_K_M.gguf")
    assert c10["te"]["path"] == "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf"
    assert c10["vae"]["path"] == "split_files/vae/qwen_image_vae.safetensors"

    # 3. 2.1 Turbo 生图命令：--llm 文本编码器 + --vae + 固定 sigma 计划 + CFG 1.0
    turbo = tmp_path / "qwen-image-2.1-turbo-Q4_K_M.gguf"
    turbo.write_bytes(_build_synthetic_gguf_bytes(
        [("general.architecture", "qwen_image")],
        [("model.diffusion_model.img_in.weight", (64, 3072)),
         ("model.diffusion_model.transformer_blocks.0.img_mlp.gate_up.weight", (3072, 16384))],
    ))
    f_vae = tmp_path / "qwen_image_2.1_vae_bf16.safetensors"
    f_te = tmp_path / "Qwen3VL-8B-Instruct-Q4_K_M.gguf"
    for fp in (f_vae, f_te):
        fp.write_bytes(b"W" * 2048)
    fake_sd = tmp_path / "sd-cli"
    fake_sd.write_bytes(b"#!/bin/sh\n")
    captured: list[list[str]] = []

    class _FakeProc:
        def __init__(self, cmd, **_kw):
            captured.append(list(cmd))
            out = Path(cmd[cmd.index("-o") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (768, 768), (10, 20, 30)).save(out)
            self.stdin = None
            self.stderr = None
            self.stdout = io.BytesIO(b"8/8\n")
            self.returncode = 0
            self.pid = 4321

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    rec = {
        "id": "unsloth/Qwen-Image-2.1-Turbo-GGUF:Q4_K_M",
        "repo_id": "unsloth/Qwen-Image-2.1-Turbo-GGUF",
        "title": "Qwen-Image-2.1-Turbo",
        "capability": "image_gen",
        "model_path": str(turbo),
        "vae_path": str(f_vae),
        "te_path": str(f_te),
        "te_kind": "llm",
        "size_bytes": 2048,
    }
    with patch.object(eng, "_resolve_engine_binary", return_value=fake_sd), \
         patch("subprocess.Popen", side_effect=_FakeProc):
        res = eng.generate_image(rec, "glass icon", width=768, height=768, steps=4)
    assert Path(res["image_path"]).is_file()
    cmd = captured[-1]
    assert cmd[cmd.index("--llm") + 1] == str(f_te)
    assert cmd[cmd.index("--vae") + 1] == str(f_vae)
    assert cmd[cmd.index("--sigmas") + 1] == "qwen-image-2.1-turbo"
    assert cmd[cmd.index("--cfg-scale") + 1] == "1.00"


def test_market_dynamic_sorting_category_live_feed_url_paste_and_responsive_bar(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from services._gguf.remote_feed_mixin import _extract_direct_repo_spec, _parse_remote_timestamp
    from services.gguf_model_service import GgufModelService, OFFICIAL_SEED_REPOS
    from views.ai.local_ai_view import LocalAiView

    assert _extract_direct_repo_spec("https://huggingface.co/unsloth/Qwen3.8-27B-GGUF/tree/main") == (
        "unsloth/Qwen3.8-27B-GGUF",
        "huggingface",
    )
    assert _extract_direct_repo_spec("https://hf-mirror.com/bartowski/Flux-Dev-GGUF") == (
        "bartowski/Flux-Dev-GGUF",
        "huggingface",
    )
    assert _extract_direct_repo_spec("https://www.modelscope.cn/models/Qwen/Qwen3-VL-8B-Instruct-GGUF/files") == (
        "Qwen/Qwen3-VL-8B-Instruct-GGUF",
        "modelscope",
    )
    assert _extract_direct_repo_spec("unsloth/Qwen3.8-Flash-Next-GGUF") == (
        "unsloth/Qwen3.8-Flash-Next-GGUF",
        "modelscope",
    )
    assert _extract_direct_repo_spec("千问 识图") is None
    assert _parse_remote_timestamp("2026-12-15T02:55:55.000Z") > 1700000000
    assert _parse_remote_timestamp(1797300703000) == 1797300703

    cfg = _TempConfig(tmp_path)
    svc = GgufModelService.instance(cfg)
    now_epoch = int(time.time())
    ms_seen: list[tuple[str, str, int]] = []

    def _fake_ms(kw: str, *, page_size: int = 24, sort_by: str = "Default", page_number: int = 1):
        ms_seen.append((kw, sort_by, page_number))
        return [
            {
                "repo_id": "community/Hot-Today-MS-GGUF",
                "source": "modelscope",
                "title": "Hot-Today-MS",
                "org": "community",
                "capability": "music_gen" if "Music" in kw else "chat",
                "tags": ["gguf", "music-generation"] if "Music" in kw else ["gguf"],
                "downloads": 850_000,
                "updated_ts": now_epoch - 600,
                "_best_rank": 0,
                "_live_hit": True,
                "summary": "社区今日热门模型",
            },
            {
                "repo_id": "community/Mega-Download-MS-GGUF",
                "source": "modelscope",
                "title": "Mega-Download-MS",
                "org": "community",
                "capability": "music_gen" if "Music" in kw else "chat",
                "tags": ["gguf"],
                "downloads": 9_800_000,
                "updated_ts": now_epoch - 86400 * 180,
                "_best_rank": 6,
                "_live_hit": True,
                "summary": "历史超高下载模型",
            },
        ]

    def _fake_hf(kw: str, *, limit: int = 24, sort: str = "trendingScore"):
        return [
            {
                "repo_id": "hf-lab/Trending-Star-HF-GGUF",
                "source": "huggingface",
                "title": "Trending-Star-HF",
                "org": "hf-lab",
                "capability": "music_gen" if "Music" in kw else "chat",
                "tags": ["gguf"],
                "downloads": 1_200_000,
                "trending_score": 920.0,
                "updated_ts": now_epoch - 120,
                "_best_rank": 0,
                "_live_hit": True,
                "summary": "HF 实时飙升模型",
            }
        ]

    seed_keys = {s["repo_id"].lower() for s in OFFICIAL_SEED_REPOS}
    with patch.object(svc, "_query_modelscope_gguf", side_effect=_fake_ms), \
         patch.object(svc, "_query_huggingface_gguf", side_effect=_fake_hf):
        trending_rows = svc.fetch_official_feed(category="all", sort_by="trending", force_refresh=True)
        latest_rows = svc.fetch_official_feed(category="all", sort_by="latest", force_refresh=True)
        dl_rows = svc.fetch_official_feed(category="all", sort_by="downloads", force_refresh=True)
        curated_rows = svc.fetch_official_feed(category="all", sort_by="curated", force_refresh=True)
        music_rows = svc.fetch_official_feed(category="music_gen", sort_by="trending", force_refresh=True)

    # 1. 默认「实时热榜」首屏由真实双源热门模型占据，HuggingFace 高热模型不再被压制在内置种子之后
    top3_trending = [r["repo_id"] for r in trending_rows[:3]]
    assert "hf-lab/Trending-Star-HF-GGUF" in top3_trending
    assert "community/Hot-Today-MS-GGUF" in top3_trending
    assert trending_rows[0]["repo_id"].lower() not in seed_keys

    # 2. 「最新更新」按真实时间戳降序，「下载最多」按下载量降序，「官方精选」优先展示内置校准种子
    assert latest_rows[0]["repo_id"] == "hf-lab/Trending-Star-HF-GGUF"
    assert dl_rows[0]["repo_id"] == "community/Mega-Download-MS-GGUF"
    assert curated_rows[0]["repo_id"].lower() in seed_keys

    # 3. 切换到细分模态标签时主动按模态关键词联网补流
    assert any("Music" in kw for kw, _, _ in ms_seen)
    assert any(r["repo_id"] == "hf-lab/Trending-Star-HF-GGUF" for r in music_rows)

    # 4. 直接粘贴仓库链接时精准置顶目标仓库
    with patch.object(
        svc,
        "_probe_direct_repo_entry",
        return_value={
            "repo_id": "custom-org/Direct-Paste-GGUF",
            "source": "huggingface",
            "title": "Direct-Paste",
            "org": "custom-org",
            "capability": "chat",
            "tags": ["gguf"],
            "downloads": 42,
            "updated_ts": now_epoch,
            "_best_rank": 0,
            "_live_hit": True,
            "_direct_hit": True,
            "summary": "直达仓库",
        },
    ), patch.object(svc, "_query_modelscope_gguf", return_value=[]), \
       patch.object(svc, "_query_huggingface_gguf", return_value=[]):
        direct_rows = svc.fetch_official_feed(
            query="https://huggingface.co/custom-org/Direct-Paste-GGUF",
            force_refresh=True,
        )
    assert direct_rows[0]["repo_id"] == "custom-org/Direct-Paste-GGUF"

    # 5. 验证模型广场顶栏排序选择器、窄窗口自适应折叠、卡片复用、内存秒切与触底无感加载（无丑陋 OutlinedButton）
    page = _fake_page()
    view = LocalAiView(page, cfg)
    big_rows = [
        {
            "repo_id": f"org/Model-{i}-GGUF",
            "source": "modelscope",
            "title": f"Model-{i}",
            "org": "org",
            "capability": "video_gen",
            "downloads": 1000 + i,
            "rec_bytes": 2 * (1024 ** 3),
            "_size_probed": True,
            "summary": "demo",
        }
        for i in range(30)
    ]
    view._market_mem_cache[("video_gen", "trending")] = big_rows
    with patch.object(svc, "fetch_official_feed") as mock_feed, \
         patch.object(view, "_inspect_repo_async"):
        view._on_market_cat_change("video_gen")
        assert mock_feed.call_count == 0
    assert view._market_visible_limit == 20
    first_card_ref = view.repo_list_col.controls[0]
    assert not any(isinstance(c, ft.OutlinedButton) for c in view.repo_list_col.controls)

    # 触底滚动自动从内存列表展开下一批，且既有卡片实例零重建复用
    view._on_repo_list_scroll(SimpleNamespace(pixels=460.0, max_scroll_extent=500.0))
    assert view._market_visible_limit == 30
    assert view.repo_list_col.controls[0] is first_card_ref

    for test_w in (1220, 880, 720):
        view._on_market_filter_bar_resize(SimpleNamespace(width=test_w))
        assert _walk_layout_violations(view) == []
    assert view.market_search_btn.is_compact is True
    assert view.market_refresh_btn.is_compact is True
