"""本地 Agent 与模型直连接口的集成边界。"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from unittest.mock import patch

import httpx
from PIL import Image
import pytest

from mcp_server.handlers import call_handler
from services.local_ai_agent_harness import LocalAgentHarness, ensure_builtin_mtools_handlers
from services.local_ai_api_server import LocalAiApiServer
from services.local_ai_engine_service import LocalAiEngineService
from services.gguf_model_service import GgufModelService
from tests.test_local_ai_studio import _TempConfig


def test_api_is_model_only_even_if_desktop_agent_is_enabled(tmp_path: Path):
    """用真正的 HTTP 请求捕获后端收到的完整 JSON，覆盖 OpenAI、Ollama 和 MCP。"""
    received = []
    busy = []

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, req))
            busy.append(eng._active_generations > 0 and not eng.unload_model(force=False))
            self.send_response(200)
            if req.get("stream"):
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"raw"}}]}\n\n'
                                 b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
            else:
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"role":"assistant","content":"untouched"}}]}')

    cfg = _TempConfig(tmp_path)
    model = tmp_path / "Qwen4.gguf"
    model.write_bytes(b"GGUF")
    rec = GgufModelService.instance(cfg).import_local_gguf(model, capability="chat")
    ensure_builtin_mtools_handlers(cfg)
    eng = LocalAiEngineService.instance(cfg)
    api = LocalAiApiServer(cfg)
    backend = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    upstream = f"http://127.0.0.1:{backend.server_port}/v1"
    messages = [{"role": "system", "content": "caller"}, {"role": "user", "content": "压缩图片，不要改写。"}]
    tools = [{"type": "function", "function": {"name": "caller_tool", "parameters": {"type": "object"}}}]
    body = {"messages": messages, "model": rec["id"], "tools": tools, "max_tokens": 7,
            "chat_template_kwargs": {"enable_thinking": False}, "temperature": 0, "stream": True}
    try:
        api.save_config({"api_key": "local-fixture"})
        base = api.start(port=0, allow_lan=False).removesuffix("/v1")
        with (
            patch.object(eng, "load_model"),
            patch.object(eng, "_loaded_model", rec),
            patch.object(type(eng), "api_base_url", upstream),
            patch.object(LocalAgentHarness, "run_turn", side_effect=AssertionError("禁止 API 调用 Agent")),
            httpx.Client(base_url=base, headers={"Authorization": "Bearer local-fixture"}, trust_env=False, timeout=5.0) as client,
        ):
            r = client.post("/v1/chat/completions", json=body)
            assert r.status_code == 200 and "data: [DONE]" in r.text
            assert received[-1] == ("/v1/chat/completions", body)
            r = client.post("/api/chat", json={"messages": messages, "tools": tools, "stream": False})
            assert r.json()["message"]["content"] == "untouched"
            assert received[-1][1] == {"messages": messages, "tools": tools, "stream": False}
            r = client.post("/api/generate", json={"system": "caller", "prompt": messages[1]["content"],
                            "options": {"temperature": 0, "num_predict": 3}, "stream": True})
            assert [json.loads(line)["done"] for line in r.text.splitlines()] == [False, True]
            assert received[-1][1] == {"messages": messages, "max_tokens": 3, "temperature": 0, "stream": True}
            r = json.loads(call_handler("mtools_local_ai", action="chat", model_id=rec["id"],
                                        prompt="我会做什么", enable_agent=True, web_search=True))
            assert r["ok"] and r["answer"] == "untouched"
            assert received[-1][1] == {"messages": [{"role": "user", "content": "我会做什么"}]}
            assert len(received) == 4
            assert busy == [True] * 4 and eng._active_generations == 0
            assert not eng.unload_model(force=False, expected_id="another-model")
    finally:
        api.stop()
        backend.shutdown()
        backend.server_close()


@pytest.mark.parametrize(("query", "tool_id"), [
    ("图片压缩", "image.compress"),
    ("帮我把这张图片高清放大 2 倍", "image.enhance"),
    ("把背景去掉", "image.background"),
    ("把它转成 WebP", "image.format"),
    ("合并PDF", "others.pdf_tool"),
    ("从视频里提取音频", "video.extract_audio"),
    ("提取发票金额，汇总成 Excel", "others.invoice_extractor"),
    ("mtools_image_resize", "image.resize"),
])
def test_catalog_accepts_natural_language_and_mcp_names(query, tool_id):
    from services._local_ai_engine.agent_catalog import rank_tools
    assert rank_tools(query)[0] == tool_id


def _tool(name, **kwargs):
    return {"type": "function", "function": {"name": name, "arguments": json.dumps(kwargs)}}


def test_task_recovers_unexecuted_steps_and_reuses_verified_output(tmp_path):
    cfg = _TempConfig(tmp_path)
    engine = LocalAiEngineService(cfg)
    agent = LocalAgentHarness(engine, cfg)
    image = tmp_path / "原图.png"
    Image.new("RGB", (320, 240), (50, 100, 190)).save(image)
    user = {"role": "user", "content": "先把这张图等比缩放到宽度160像素，然后转成WebP", "images": [str(image)]}
    events = []
    resize = _tool("mtools_image_resize", input_path="@input1", width=160)
    convert = _tool("mtools_invoke", tool_id="image.format", params={"input_path": "@last", "target_format": "webp"})

    def stream(messages, **kwargs):
        i = sum(m["role"] == "tool" for m in messages)
        if i == 0:
            assert "@input1" in messages[0]["content"]
            return {"tool_calls": [_tool("mtools_search", query="图片缩放")]}
        if i == 1 and not kwargs.get("require_tool"):
            return {"answer": "已完成，输出路径为 X:/fake.webp"}
        if i == 1:
            assert kwargs["tools"][0]["function"]["name"] == "mtools_image_resize"
            return {"tool_calls": [resize]}
        if i == 2:
            assert "@result1" in json.loads(messages[-1]["content"])["verified_outputs"]
            return {"tool_calls": [resize, convert]}
        return {"answer": "已完成缩放和转换"}

    with patch.object(engine, "stream_chat_completion", side_effect=stream):
        res = agent.run_turn([user], session_id="images", on_step_event=lambda event: events.append(event["type"]))
    assert "repair" in events and "fake" not in res["answer"]
    assert [s["status"] for s in res["agent_steps"]] == ["ok", "ok", "skipped", "ok"]
    assert [s["status"] for s in res["agent_report"]["plan"]] == ["ok", "ok"]
    assert res["agent_report"]["verified_files"] == 2
    png, webp = res["artifacts"]["images"]
    with Image.open(webp) as out:
        assert (out.format, out.size) == ("WEBP", (160, 120))
    follow_up = [user, {"role": "assistant", "image_path": webp, "agent_files": [png]},
                 {"role": "user", "content": "把上一步结果转成 jpg"}]
    with patch.object(engine, "stream_chat_completion", side_effect=[
        {"tool_calls": [_tool("mtools_image_format", input_path="@previous1", target_format="jpg")]},
        {"answer": "已转换"},
    ]) as call:
        again = agent.run_turn(follow_up, session_id="images")
    assert "@previous1" in call.call_args.args[0][0]["content"]
    with Image.open(again["artifacts"]["images"][0]) as out:
        assert (out.format, out.size) == ("JPEG", (160, 120))
    assert not user.get("tool_calls")


def test_no_actions_after_denial_and_no_cross_session_references(tmp_path):
    cfg = _TempConfig(tmp_path)
    engine = LocalAiEngineService(cfg)
    agent = LocalAgentHarness(engine, cfg)
    target = tmp_path / "external.txt"
    calls = [_tool("fs_write_or_patch", path=str(target), content="data"),
             _tool("fs_write_or_patch", path="other.txt", content="not authorized")]
    with patch.object(engine, "stream_chat_completion", side_effect=[{"tool_calls": calls}, {"answer": "已停止"}]):
        res = agent.run_turn([{"role": "user", "content": "写入文件"}], session_id="sandbox",
                             on_confirm_request=lambda t: agent.broker.resolve(t.ticket_id, "deny"))
    assert [x["status"] for x in res["agent_steps"]] == ["denied", "skipped"]
    assert not target.exists() and not (agent.session_workspace("sandbox") / "other.txt").exists()
    with patch.object(engine, "stream_chat_completion", side_effect=[
        {"tool_calls": [_tool("mtools_image_resize", input_path="@previous1", width=150)]},
        {"answer": "未找到文件"},
    ]):
        res = agent.run_turn([{"role": "user", "content": "修改文件尺寸"}], session_id="other")
    assert res["agent_report"]["failed"] == 1
    assert "失效" in res["agent_steps"][0]["detail"]


def test_agent_modes_and_bounded_observations(tmp_path):
    cfg = _TempConfig(tmp_path)
    engine = LocalAiEngineService(cfg)
    agent = LocalAgentHarness(engine, cfg)
    def enabled(text):
        return agent._should_expose_tools_for_turn([{"role": "user", "content": text, "images": ["x.png"]}])
    assert not enabled("这是什么应用图标？")
    assert enabled("把这个做成应用图标")
    cfg.set_config_value("local_ai_agent_mode", "chat")
    assert not enabled("帮我用工具把图片压缩")
    cfg.set_config_value("local_ai_agent_mode", "agent")
    assert enabled("看一下")
    assert not enabled("不要使用工具，只解释图片内容")
    snippet = agent._truncate_observation({"output_path": "result.png", "result": "data\n" * 5000}, max_chars=500)
    assert len(snippet) <= 500 and json.loads(snippet)["output_path"] == "result.png"


def test_stdio_mcp_exact_routing_schema_and_structured_result(tmp_path):
    import sys

    script = tmp_path / "fixture_mcp.py"
    script.write_text(
        "from mcp.server.mcpserver import MCPServer\n"
        "server = MCPServer('test')\n"
        "@server.tool()\n"
        "def add(a: int, b: int) -> dict[str, int]:\n"
        "    return {'total': a + b}\n"
        "server.run(transport='stdio')\n", encoding="utf-8",
    )
    cfg = _TempConfig(tmp_path)
    agent = LocalAgentHarness(LocalAiEngineService(cfg), cfg)
    agent.external_mcp.upsert_server({"id": "math-local", "command": sys.executable, "args": [str(script)]})
    assert agent.external_mcp.find_enabled_server("") is None
    assert agent.external_mcp.find_enabled_server("math") is None
    tool = agent._exec_mcp_discover({"server": "math-local", "query": "add"})["tool"]
    assert set(tool["input_schema"]["required"]) == {"a", "b"}
    with patch.object(agent.external_mcp, "call_tool") as invoke:
        invalid = agent._exec_mcp_call({"server": "math-local", "tool": "add", "arguments": {"a": 2}})
        assert not invalid["ok"] and "b" in invalid["error"]
        invoke.assert_not_called()
    result = agent._exec_mcp_call({"server": "math-local", "tool": "add", "arguments": {"a": 2, "b": 7}})
    assert result["ok"] and result["structured_content"]["total"] == 9


def test_mcp_pagination_and_cache(tmp_path):
    from types import SimpleNamespace

    cfg = _TempConfig(tmp_path)
    mgr = LocalAgentHarness(LocalAiEngineService(cfg), cfg).external_mcp
    calls = []

    async def page(*, params=None):
        calls.append(params.cursor if params else None)
        tool = SimpleNamespace(name="second" if params else "first", input_schema={"type": "object"})
        return SimpleNamespace(tools=[tool], next_cursor=None if params else "next")

    async def session(server, callback):
        return await callback(SimpleNamespace(list_tools=page))

    with patch.object(mgr, "_with_session_async", session):
        for _ in range(2):
            assert [t["name"] for t in mgr.list_tools({"id": "demo"})] == ["first", "second"]
    assert calls == [None, "next"]


def test_desktop_catalog_search_and_handoff_keeps_draft(tmp_path):
    from tests.test_local_ai_studio import _fake_page
    from tests.test_ui_layout_audit import _walk_layout_violations
    from views.ai.local_ai_view import LocalAiView

    cfg = _TempConfig(tmp_path)
    page = _fake_page()
    page.session = None
    view = LocalAiView(page, cfg)
    view.prompt_input.value = "保留原稿"
    view._switch_to_mode("mcp")
    view._open_agent_catalog()
    dialog = page.show_dialog.call_args.args[0]
    fields, count, results = dialog.content.content.controls
    search, category = fields.controls
    from mcp_server.tool_ids import TOOL_ID_MAP
    assert str(len(TOOL_ID_MAP)) in count.value
    assert _walk_layout_violations(dialog) == []
    results.controls[-1].on_click(object())
    assert len(results.controls) > 20
    search.value = "图片压缩"
    search.on_change(object())
    first = results.controls[0].content
    assert first.controls[0].controls[1].value == "image.compress"
    first.controls[-1].on_click(object())
    assert view._active_mode == "studio"
    assert view.prompt_input.value.startswith("保留原稿") and "image.compress" in view.prompt_input.value
    assert not view._is_generating
