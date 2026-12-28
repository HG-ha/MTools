"""桌面对话上下文的跨轮恢复、压缩边界及本地模型装载回归。"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import threading
from unittest.mock import patch

import httpx
import pytest

from services._local_ai_engine.agent_turn import AgentTurn
from services._local_ai_engine.context_window import (
    ContextExpansion, MemoryEstimate, fit_chat_history, history_for_chat,
)
from services._local_ai_engine.desktop_context import DesktopContext, checkpoint
from services._local_ai_engine.llama_runtime_mixin import _llama_auto_args
from services.gguf_model_service import GgufModelService
from services.local_ai_engine_service import LocalAiEngineService, _enrich_record_gguf_meta
from tests.test_local_ai_studio import _TempConfig, _build_synthetic_gguf_bytes, _fake_page
from views.ai.local_ai_view import LocalAiView


def _session():
    messages = []
    for i in range(8):
        messages.extend([
            {"role": "user", "content": f"record-{i} " + "note. " * 36},
            {"role": "assistant", "content": "noted", "thinking": "private_reasoning_value"},
        ])
    messages.append({"role": "user", "content": "next question"})
    return {"id": "sample", "messages": messages, "context_instructions": "Keep exact project names."}


def _wire(session):
    system = {"role": "system", "content": session["context_instructions"]}
    return [system, *history_for_chat(session["messages"], 2048, start=checkpoint(session).get("through", 0))]


def test_compact_persist_resume_restore(tmp_path: Path):
    cfg = _TempConfig(tmp_path)
    engine = LocalAiEngineService(cfg)
    session = _session()
    result_file = tmp_path / "result.csv"
    result_file.write_text("a,b", encoding="utf-8")
    session["messages"][1]["agent_files"] = [str(result_file)]
    original = copy.deepcopy(session["messages"])
    summary_calls = []

    def backend(request):
        req = json.loads(request.content)
        if request.url.path.endswith("input_tokens"):
            n = sum(len(m["content"]) for m in req["messages"])
            return httpx.Response(200, json={"input_tokens": n})
        summary_calls.append(req)
        assert "tools" not in req and not req["chat_template_kwargs"]["enable_thinking"]
        assert "private_reasoning_value" not in str(req) and "next question" not in str(req)
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"release: CEDAR"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

    with httpx.Client(transport=httpx.MockTransport(backend)) as client:
        context = DesktopContext(session, threading.Event())
        raw = _wire(session)
        payload = {"messages": raw, "max_tokens": 256}
        fit_chat_history(client, "http://test", payload, 2048, desktop_context=context, original=raw)
        assert payload["messages"][0] == raw[0] and payload["messages"][-3:] == raw[-3:]
        assert "release: CEDAR" in str(payload) and "record-3 " not in str(payload)
        assert session["messages"] == original
        assert session["context_usage"]["input"] < 1100
        assert len(summary_calls) == 1 and checkpoint(session)["through"] == 12
        # 同一 Agent 回合的后续请求仍以首次调用为边界，工具调用与返回内容一起保留。
        tools = [{"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
                 {"role": "tool", "tool_call_id": "1", "content": "output" * 200}]
        chain = raw + tools
        payload = {"messages": chain, "max_tokens": 256}
        fit_chat_history(client, "http://test", payload, 2048, desktop_context=context, original=chain)
        assert payload["messages"][-3:] == chain[-3:] and len(summary_calls) == 1
        engine.save_sessions([session])
        restored = engine.load_sessions()[0]
        restored["messages"].extend([{"role": "assistant", "content": "done"}, {"role": "user", "content": "follow up"}])
        raw = _wire(restored)
        payload = {"messages": raw, "max_tokens": 256}
        fit_chat_history(client, "http://test", payload, 2048,
                         desktop_context=DesktopContext(restored, threading.Event()), original=raw)
        assert len(summary_calls) == 1 and "release: CEDAR" in str(payload)
        assert AgentTurn.from_history(raw, references=checkpoint(restored)["references"]).refs["@previous1"] == str(result_file)
        assert "@previous1" not in AgentTurn.from_history(raw).refs

    view = LocalAiView(_fake_page(), cfg)
    initial = view._current_session()
    assert view._handle_context_command("/context", {})
    dialog = view._saved_page.show_dialog.call_args.args[0]
    assert "12" in dialog.content.content.controls[0].value
    dialog.actions[0].controls[-1].controls[0].on_click(None)
    assert not checkpoint(initial) and initial["messages"] == original
    assert initial["context_instructions"] == session["context_instructions"]


def test_incomplete_summary_is_not_committed_and_cancellation_is_not_swallowed():
    session = _session()
    old = {"through": 2, "summary": "keep me", "revision": 1}
    session["context_checkpoint"] = dict(old)
    raw = _wire(session)
    cancel = threading.Event()
    attempts = []

    def backend(request):
        if request.url.path.endswith("input_tokens"):
            # 原始请求触发压缩，压缩模型自己的输入可以放入窗口。
            count = 320 if len(json.loads(request.content)["messages"]) == 2 else 1750
            return httpx.Response(200, json={"input_tokens": count})
        attempts.append(True)
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"partial"},"finish_reason":"length"}]}\n\n')

    with httpx.Client(transport=httpx.MockTransport(backend)) as client:
        context = DesktopContext(session, cancel)
        for _ in range(2):
            payload = {"messages": raw, "max_tokens": 120}
            fit_chat_history(client, "http://test", payload, 2048, desktop_context=context, original=raw)
            assert "keep me" in str(payload) and "partial" not in str(payload)
        assert context.warning and len(attempts) == 1
        cancel.set()
        with pytest.raises(InterruptedError):
            DesktopContext(session, cancel).prepare(client, "http://test", {"messages": raw}, raw, 2048, 120, 0)
    assert checkpoint(session) == old


def test_mixed_directory_projectors_do_not_leak_between_models(tmp_path: Path):
    text, vision, proj = [tmp_path / n for n in ("one.gguf", "two.gguf", "mmproj.gguf")]
    for path, arch in [(text, "qwen3"), (vision, "qwen3vl")]:
        path.write_bytes(_build_synthetic_gguf_bytes(
            [("general.architecture", arch), ("general.basename", arch), (arch + ".context_length", 32768)], []))
    proj.write_bytes(_build_synthetic_gguf_bytes(
        [("general.architecture", "clip"), ("general.type", "mmproj"), ("general.basename", "qwen3vl"),
         ("clip.has_vision_encoder", True)], []))
    service = GgufModelService.instance(_TempConfig(tmp_path))
    assert service.import_local_gguf(text)["mmproj_path"] == ""
    assert service.import_local_gguf(vision)["mmproj_path"] == str(proj)
    assert service.import_local_gguf(text, mmproj_path=proj)["mmproj_path"] == str(proj)
    for path in (text, vision):
        rec = {"model_path": str(path)}
        _enrich_record_gguf_meta(rec)
        assert bool(rec.get("mmproj_path")) == (path == vision)


def test_large_kv_budget_preserves_room_and_can_grow(tmp_path: Path):
    model, projector = tmp_path / "model.gguf", tmp_path / "mmproj.gguf"
    model.write_bytes(b"GGUF")
    projector.write_bytes(b"GGUF")
    estimate = MemoryEstimate(3100, 9216, 12041, 9216)
    assert estimate.startup_context(65536, 10300) == 32768
    assert estimate.startup_context(65536, 20000) == 65536
    with patch("services.gguf_model_service.detect_hardware_budget", return_value={"free_vram_gb": 10, "vram_gb": 12}):
        flags = _llama_auto_args(model, str(projector), 0, set(), device_mib=estimate.device_mib)
        assert "--no-mmproj-offload" in flags and int(flags[flags.index("--fit-target")+1]) > 2560
    with patch("services._local_ai_engine.context_window._count", side_effect=[100, 18000]):
        assert fit_chat_history(None, "", {"messages": [], "max_tokens": -1}, 32768, ceiling=262144) == 32668
        with pytest.raises(ContextExpansion):
            fit_chat_history(None, "", {"messages": [], "max_tokens": -1}, 32768, ceiling=262144)
