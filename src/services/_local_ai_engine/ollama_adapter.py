"""Ollama 与 llama-server 之间的协议转换。此处不引入桌面对话状态或工具。"""

from __future__ import annotations

import json
import time
from typing import Any


def _message(msg: dict[str, Any]) -> dict[str, Any]:
    item = dict(msg)
    images = item.pop("images", None)
    if images:
        text = item.get("content")
        if isinstance(text, list):
            parts = list(text)
        else:
            parts = [{"type": "text", "text": text or ""}]
        for encoded in images:
            if not isinstance(encoded, str):
                raise ValueError("images 请传入 base64 图片")
            mime = "png" if encoded.startswith("iVBOR") else "jpeg"
            url = encoded if encoded.startswith("data:") else f"data:image/{mime};base64,{encoded}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        item["content"] = parts
    if item.get("tool_calls"):
        copied_calls = []
        for call in item["tool_calls"]:
            if not isinstance(call, dict):
                copied_calls.append(call)
                continue
            c = dict(call)
            if isinstance(c.get("function"), dict):
                fn = dict(c["function"])
                if "arguments" in fn and fn["arguments"] is not None and not isinstance(fn["arguments"], str):
                    fn["arguments"] = json.dumps(fn["arguments"], ensure_ascii=False)
                c["function"] = fn
            copied_calls.append(c)
        item["tool_calls"] = copied_calls
    if "thinking" in item:
        item["reasoning_content"] = item.pop("thinking")
    return item


def ollama_request(path: str, body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    wire = dict(body.get("options") or {})
    if "num_predict" in wire:
        wire["max_tokens"] = wire.pop("num_predict")
    for key in ("model", "stream", "temperature", "max_tokens", "tools", "tool_choice", "stop",
                "seed", "top_p", "top_k", "min_p", "chat_template_kwargs", "response_format"):
        if key in body and key not in wire:
            wire[key] = body[key]
    wire.setdefault("stream", True)
    if path == "/api/generate" and body.get("raw"):
        wire["prompt"] = body.get("prompt") or ""
        if "suffix" in body:
            wire["suffix"] = body["suffix"]
        return "/completions", wire
    if path == "/api/generate":
        messages = []
        if "system" in body and body.get("system") is not None:
            messages.append({"role": "system", "content": body.get("system") or ""})
        messages.append(_message({"role": "user", "content": body.get("prompt") or "", "images": body.get("images")}))
    else:
        messages = [_message(m) for m in body.get("messages") or []]
    wire["messages"] = messages
    if "think" in body:
        if isinstance(body["think"], bool):
            wire["chat_template_kwargs"] = {**(wire.get("chat_template_kwargs") or {}), "enable_thinking": body["think"]}
        else:
            wire["reasoning_effort"] = body["think"]
    if body.get("format") == "json":
        wire["response_format"] = {"type": "json_object"}
    elif isinstance(body.get("format"), dict):
        wire["response_format"] = {"type": "json_object", "schema": body["format"]}
    return "/chat/completions", wire


def ollama_response(path: str, model: str, data: dict[str, Any], *, stream: bool) -> dict[str, Any]:
    if "error" in data:
        return {"error": data["error"]}
    choice = data["choices"][0]
    message = choice.get("delta" if stream else "message") or {}
    reason = choice.get("finish_reason")
    out = {"model": model, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "done": not stream or bool(reason)}
    if reason:
        out["done_reason"] = reason
    text = message.get("content") or choice.get("text") or ""
    if path == "/api/generate":
        out["response"] = text
        target = out
    else:
        target = out["message"] = {"role": "assistant", "content": text}
    if message.get("reasoning_content"):
        target["thinking"] = message["reasoning_content"]
    if message.get("tool_calls"):
        copied_calls = []
        for call in message["tool_calls"]:
            c = dict(call) if isinstance(call, dict) else call
            if isinstance(c, dict):
                fn = dict(c.get("function") or {})
                if isinstance(fn.get("arguments"), str):
                    try:
                        fn["arguments"] = json.loads(fn["arguments"])
                    except ValueError:
                        pass  # 流中的参数可能还没有完整到达
                c["function"] = fn
            copied_calls.append(c)
        target["tool_calls"] = copied_calls
    return out
