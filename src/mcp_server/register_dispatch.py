# -*- coding: utf-8 -*-
from __future__ import annotations

import inspect
import json
from typing import Annotated, Any, Literal

from pydantic import Field

from mcp_server.action_guides import TOOL_GUIDES
from mcp_server.handlers import call_handler, get_handler
from mcp_server.helpers import fail, ok
from mcp_server.schema_types import atomic_tool_name
from mcp_server.tool_ids import TOOL_ID_MAP

ToolId = Literal[tuple(sorted(TOOL_ID_MAP.keys()))]  # type: ignore[valid-type]

_TOOL_ID_DESC = (
    f"桌面版工具 ID，共 {len(TOOL_ID_MAP)} 项。例: image.compress, video.convert, others.pdf_tool。"
    "完整列表请调 mtools_tool_ids；参数说明请调 mtools_help(tool_id)。"
    "也可直接调用原子工具如 mtools_image_compress（参数更少、schema 更清晰）。"
)


def resolve_tool_dispatch(
    tool_id: str,
    params: dict[str, Any],
    *,
    strict_action: bool = False,
) -> tuple[str, dict[str, Any]]:
    """统一解析 tool_id -> (mcp_tool, remapped_params)，供 mtools_run 与桌面 Agent 共用。"""
    if tool_id not in TOOL_ID_MAP:
        raise ValueError(f"未知 tool_id: {tool_id}")
    mcp_tool, default_action = TOOL_ID_MAP[tool_id]
    out = dict(params)
    if strict_action and out.get("action") and out["action"] != default_action:
        raise ValueError(f"{tool_id} 对应 {default_action}，不允许改用其他 action，请重新检索 tool_id")
    out["action"] = default_action
    if tool_id == "dev.encoding" and out.get("encoding_action") == "convert":
        out["action"] = "encoding_convert"
    out.pop("encoding_action", None)
    if tool_id == "dev.json_viewer" and out.get("json_action") == "minify":
        out["action"] = "json_minify"
    out.pop("json_action", None)
    if tool_id == "dev.websocket_client":
        mcp_tool = "mtools_websocket"
        if "ws_action" in out:
            out["action"] = out.pop("ws_action")
    return mcp_tool, out


def register(mcp) -> None:
    @mcp.tool()
    def mtools_run(
        tool_id: Annotated[ToolId, Field(description=_TOOL_ID_DESC)],
        params_json: Annotated[
            str,
            Field(
                description=(
                    "JSON 参数字符串。调用前用 mtools_help(tool_id) 查看 required_params 与 example。"
                    '例: {"input_path":"C:/a.jpg","quality":"high"}'
                ),
                examples=['{"input_path": "C:/photos/a.jpg", "quality": "high"}'],
            ),
        ] = "{}",
    ) -> str:
        """统一入口：按 tool_id 执行任意 MTools 能力。

        推荐优先使用同名原子工具（如 mtools_image_compress），schema 更清晰。
        本工具适合已知道参数结构的批量调用。
        """
        if tool_id not in TOOL_ID_MAP:
            return fail(f"未知 tool_id: {tool_id}")
        try:
            params = json.loads(params_json) if params_json.strip() else {}
            if not isinstance(params, dict):
                return fail("params_json 必须是 JSON 对象")
        except json.JSONDecodeError as exc:
            return fail(f"params_json 解析失败: {exc}")

        try:
            mcp_tool, params = resolve_tool_dispatch(tool_id, params)
        except ValueError as exc:
            return fail(str(exc))

        handler = get_handler(mcp_tool)
        if handler is not None:
            try:
                sig = inspect.signature(handler)
            except (TypeError, ValueError):
                sig = None
            if sig is not None and not any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                unknown = sorted(set(params.keys()) - set(sig.parameters.keys()))
                if unknown:
                    return fail(f"工具 {tool_id} 不支持的参数: {', '.join(unknown)}")
        try:
            return call_handler(mcp_tool, **params)
        except TypeError as exc:
            return fail(f"参数错误: {exc}")

    @mcp.tool()
    def mtools_tool_ids() -> str:
        """返回全部 tool_id、原子 MCP 工具名、默认 action。"""
        items = [
            {
                "tool_id": k,
                "atomic_tool": atomic_tool_name(k),
                "mcp_tool": v[0],
                "action": v[1],
                "summary": TOOL_GUIDES.get(k, {}).get("summary", ""),
            }
            for k, v in sorted(TOOL_ID_MAP.items())
        ]
        return ok({
            "count": len(items),
            "tools": items,
            "standalone_mcp_tools": ["mtools_local_ai", "mtools_websocket", "mtools_subtitle_convert"],
            "hint": "优先调用 atomic_tool 列出的工具名；本地 GGUF 大模型请调 mtools_local_ai（详见 mtools_help('mtools_local_ai')）",
        })
