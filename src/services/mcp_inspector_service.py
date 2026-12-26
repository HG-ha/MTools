# -*- coding: utf-8 -*-
"""零新增依赖 MCP 调试台服务（支持 Streamable HTTP / Stdio / SSE 协议探测与工具调用）。"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shlex
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import mcp
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from services.config_service import ConfigService


def _model_to_dict(obj: Any) -> Any:
    if obj is None:
        return None
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json", exclude_none=True)
    if isinstance(obj, dict):
        return {k: _model_to_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_model_to_dict(x) for x in obj]
    return obj


class McpInspectorService:
    """MCP 服务端连接管理、能力探测（Tools/Resources/Prompts）、Schema 表单推导与执行服务。"""

    def __init__(self, config_service: Optional[ConfigService] = None, store_path: Optional[Path] = None) -> None:
        self.config_service = config_service
        base = config_service.get_data_dir() if config_service else Path.cwd()
        self.store_path = Path(store_path) if store_path else (Path(base) / "mcp_profiles.dat")
        self._lock = threading.RLock()
        self._profiles: list[dict[str, Any]] = self._load_profiles()

    # ── 本地加密配置保管箱 ──

    def _get_crypto(self) -> tuple[str, bytes]:
        if self.config_service is not None:
            return self.config_service._secret_key, self.config_service._get_write_salt()
        secret = ConfigService._derive_secret_key()
        with ConfigService._CACHE_LOCK:
            salt = ConfigService._DEFAULT_SALT_CACHE.get(secret)
            if salt is None:
                salt = os.urandom(16)
                ConfigService._DEFAULT_SALT_CACHE[secret] = salt
        return secret, salt

    def _load_profiles(self) -> list[dict[str, Any]]:
        if not self.store_path.is_file():
            return []
        try:
            text = self.store_path.read_text(encoding="utf-8").strip()
            if not text:
                return []
            raw = base64.urlsafe_b64decode(text)
            secret, _ = self._get_crypto()
            salt, token = raw[:16], raw[16:]
            fernet = ConfigService._get_fernet(secret, salt)
            parsed = json.loads(fernet.decrypt(token).decode("utf-8"))
            if isinstance(parsed, dict) and isinstance(parsed.get("profiles"), list):
                return parsed["profiles"]
        except Exception:
            pass
        return []

    def _save_profiles(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"profiles": self._profiles}, ensure_ascii=False).encode("utf-8")
        secret, salt = self._get_crypto()
        fernet = ConfigService._get_fernet(secret, salt)
        encrypted = base64.urlsafe_b64encode(salt + fernet.encrypt(payload)).decode("ascii")
        tmp = self.store_path.with_name(f"{self.store_path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        tmp.write_text(encrypted, encoding="utf-8")
        os.replace(tmp, self.store_path)

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._profiles]

    def save_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            pid = str(profile.get("id") or uuid.uuid4().hex[:10])
            entry = {
                "id": pid,
                "name": str(profile.get("name") or "未命名 MCP 服务").strip() or "未命名 MCP 服务",
                "transport": str(profile.get("transport") or "streamable_http").strip(),
                "url": str(profile.get("url") or "").strip(),
                "headers_text": str(profile.get("headers_text") or "").strip(),
                "command_line": str(profile.get("command_line") or "").strip(),
                "env_text": str(profile.get("env_text") or "").strip(),
                "cwd": str(profile.get("cwd") or "").strip(),
            }
            for idx, cur in enumerate(self._profiles):
                if cur.get("id") == pid:
                    self._profiles[idx] = entry
                    self._save_profiles()
                    return dict(entry)
            self._profiles.append(entry)
            self._save_profiles()
            return dict(entry)

    def delete_profile(self, profile_id: str) -> bool:
        with self._lock:
            before = len(self._profiles)
            self._profiles = [p for p in self._profiles if p.get("id") != profile_id]
            if len(self._profiles) != before:
                self._save_profiles()
                return True
            return False

    # ── 配置与 JSON Schema 解析辅助 ──

    @staticmethod
    def parse_key_value_text(raw: str, *, prefer_colon: bool = False) -> dict[str, str]:
        text = (raw or "").strip()
        if not text:
            return {}
        if text.startswith("{"):
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise ValueError("JSON 配置必须是对象（键值对）")
            return {str(k): str(v) for k, v in parsed.items()}
        out: dict[str, str] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if prefer_colon:
                sep = ":" if ":" in line else ("=" if "=" in line else None)
            else:
                sep = "=" if "=" in line else (":" if ":" in line else None)
            if not sep:
                continue
            k, v = line.split(sep, 1)
            k = k.strip()
            if k:
                out[k] = v.strip()
        return out

    @staticmethod
    def parse_command_line(command_line: str) -> tuple[str, list[str]]:
        raw = (command_line or "").strip()
        if not raw:
            raise ValueError("请输入 Stdio 启动命令，例如 python server.py 或 uvx mcp-server-fetch")
        parts = shlex.split(raw, posix=(os.name != "nt"))
        if os.name == "nt":
            parts = [
                p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p
                for p in parts
            ]
        if not parts:
            raise ValueError("启动命令不能为空")
        return parts[0], parts[1:]

    @staticmethod
    def build_schema_form_fields(schema: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
        """将 MCP Tool 的 JSON Schema inputSchema 推导为前端表单字段描述符列表。"""
        if not isinstance(schema, dict):
            return []
        props = schema.get("properties")
        if not isinstance(props, dict):
            return []
        required_set = set(schema.get("required") or [])
        fields: list[dict[str, Any]] = []
        for name, spec in props.items():
            if not isinstance(spec, dict):
                spec = {}
            field_type = spec.get("type")
            if isinstance(field_type, list):
                non_null = [t for t in field_type if t != "null"]
                field_type = non_null[0] if non_null else "string"
            if not field_type and "anyOf" in spec and isinstance(spec["anyOf"], list):
                for sub in spec["anyOf"]:
                    if isinstance(sub, dict) and sub.get("type") and sub.get("type") != "null":
                        field_type = sub.get("type")
                        if "enum" in sub and "enum" not in spec:
                            spec = {**spec, "enum": sub["enum"]}
                        break
            field_type = str(field_type or "string")
            enum_vals = spec.get("enum") if isinstance(spec.get("enum"), list) else None
            fields.append(
                {
                    "name": str(name),
                    "title": str(spec.get("title") or name),
                    "type": field_type,
                    "required": str(name) in required_set,
                    "description": str(spec.get("description") or "").strip(),
                    "default": spec.get("default"),
                    "enum": [str(v) for v in enum_vals] if enum_vals else None,
                }
            )
        return fields

    @staticmethod
    def coerce_form_values(fields: list[dict[str, Any]], raw_values: dict[str, Any]) -> dict[str, Any]:
        """将动态表单收集的字符串/布尔值按 Schema 类型转换为标准 JSON 参数字典。"""
        args: dict[str, Any] = {}
        for f in fields:
            name = f["name"]
            ftype = f.get("type", "string")
            req = bool(f.get("required"))
            val = raw_values.get(name)

            if ftype == "boolean":
                if isinstance(val, bool):
                    args[name] = val
                elif isinstance(val, str) and val.strip() != "":
                    args[name] = val.strip().lower() in ("true", "1", "yes", "on")
                elif req:
                    args[name] = False
                continue

            text = "" if val is None else (val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))
            text_stripped = text.strip()
            if text_stripped == "":
                if req and f.get("default") is not None:
                    args[name] = f["default"]
                elif req and ftype == "string":
                    args[name] = ""
                elif req:
                    raise ValueError(f"必填参数 '{name}' 不能为空")
                continue

            if ftype == "integer":
                try:
                    args[name] = int(text_stripped)
                except ValueError as exc:
                    raise ValueError(f"参数 '{name}' 需要整数，当前值: {text_stripped}") from exc
            elif ftype == "number":
                try:
                    args[name] = float(text_stripped)
                except ValueError as exc:
                    raise ValueError(f"参数 '{name}' 需要数字，当前值: {text_stripped}") from exc
            elif ftype in ("object", "array"):
                try:
                    parsed = json.loads(text_stripped)
                except Exception as exc:
                    raise ValueError(f"参数 '{name}' 需要合法 JSON ({ftype}): {exc}") from exc
                args[name] = parsed
            else:
                args[name] = text
        return args

    # ── MCP 客户端底层连接上下文 ──

    @asynccontextmanager
    async def _open_session(self, config: dict[str, Any]) -> AsyncIterator[mcp.ClientSession]:
        transport = str(config.get("transport") or "streamable_http").strip().lower()
        if transport == "stdio":
            cmd_raw = str(config.get("command_line") or "").strip()
            cmd, args = self.parse_command_line(cmd_raw)
            if isinstance(config.get("args"), list):
                args = [str(a) for a in config["args"]]
            env_extra = (
                config["env"]
                if isinstance(config.get("env"), dict)
                else self.parse_key_value_text(str(config.get("env_text") or ""))
            )
            merged_env: Optional[dict[str, str]] = None
            if env_extra:
                merged_env = dict(os.environ)
                merged_env.update({str(k): str(v) for k, v in env_extra.items()})
            cwd = str(config.get("cwd") or "").strip() or None
            params = StdioServerParameters(command=cmd, args=args, env=merged_env, cwd=cwd)
            async with stdio_client(params) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with mcp.ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    yield session
        elif transport == "sse":
            url = str(config.get("url") or "").strip()
            if not url:
                raise ValueError("请输入 SSE Endpoint URL")
            headers = (
                config["headers"]
                if isinstance(config.get("headers"), dict)
                else self.parse_key_value_text(str(config.get("headers_text") or ""), prefer_colon=True)
            )
            async with sse_client(url, headers=headers or None) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with mcp.ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    yield session
        else:
            url = str(config.get("url") or "").strip()
            if not url:
                raise ValueError("请输入 Streamable HTTP Endpoint URL（如 http://127.0.0.1:8765/mcp）")
            headers = (
                config["headers"]
                if isinstance(config.get("headers"), dict)
                else self.parse_key_value_text(str(config.get("headers_text") or ""), prefer_colon=True)
            )
            async with create_mcp_http_client(headers=headers or None) as http_client:
                async with streamable_http_client(url, http_client=http_client) as streams:
                    read_stream, write_stream = streams[0], streams[1]
                    async with mcp.ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        yield session

    # ── 高阶异步与同步探测 / 调用 API ──

    async def inspect_server_async(self, config: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
        t0 = time.perf_counter()

        async def _do() -> dict[str, Any]:
            async with self._open_session(config) as session:
                init_res = getattr(session, "initialize_result", None)
                server_info = _model_to_dict(getattr(session, "server_info", None) or getattr(init_res, "serverInfo", None)) or {}
                protocol_version = str(getattr(session, "protocol_version", None) or getattr(init_res, "protocolVersion", "") or "")
                instructions = str(getattr(session, "instructions", None) or getattr(init_res, "instructions", "") or "")

                tools_list: list[dict[str, Any]] = []
                try:
                    t_resp = await session.list_tools()
                    for t in getattr(t_resp, "tools", []) or []:
                        td = _model_to_dict(t) or {}
                        schema = td.get("inputSchema") or td.get("input_schema") or {}
                        tools_list.append(
                            {
                                "name": str(td.get("name") or ""),
                                "title": str(td.get("title") or td.get("name") or ""),
                                "description": str(td.get("description") or "").strip(),
                                "inputSchema": schema,
                                "form_fields": self.build_schema_form_fields(schema),
                            }
                        )
                except Exception:
                    pass

                resources_list: list[dict[str, Any]] = []
                try:
                    r_resp = await session.list_resources()
                    for r in getattr(r_resp, "resources", []) or []:
                        rd = _model_to_dict(r) or {}
                        resources_list.append(
                            {
                                "uri": str(rd.get("uri") or ""),
                                "name": str(rd.get("name") or rd.get("uri") or ""),
                                "description": str(rd.get("description") or "").strip(),
                                "mimeType": str(rd.get("mimeType") or rd.get("mime_type") or ""),
                            }
                        )
                except Exception:
                    pass

                prompts_list: list[dict[str, Any]] = []
                try:
                    p_resp = await session.list_prompts()
                    for p in getattr(p_resp, "prompts", []) or []:
                        pd = _model_to_dict(p) or {}
                        prompts_list.append(
                            {
                                "name": str(pd.get("name") or ""),
                                "description": str(pd.get("description") or "").strip(),
                                "arguments": pd.get("arguments") or [],
                            }
                        )
                except Exception:
                    pass

                elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                return {
                    "ok": True,
                    "elapsed_ms": elapsed_ms,
                    "server_info": server_info,
                    "protocol_version": protocol_version,
                    "instructions": instructions,
                    "tools": tools_list,
                    "resources": resources_list,
                    "prompts": prompts_list,
                }

        return await asyncio.wait_for(_do(), timeout=timeout)

    async def call_tool_async(
        self,
        config: dict[str, Any],
        tool_name: str,
        arguments: Optional[dict[str, Any]] = None,
        timeout: float = 35.0,
    ) -> dict[str, Any]:
        args = dict(arguments or {})
        req_rpc = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": args},
        }
        t0 = time.perf_counter()

        async def _do() -> dict[str, Any]:
            async with self._open_session(config) as session:
                res = await session.call_tool(tool_name, args)
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                dumped = _model_to_dict(res) or {}
                is_error = bool(dumped.get("isError") or dumped.get("is_error"))
                blocks = dumped.get("content") or []
                text_parts: list[str] = []
                for blk in blocks:
                    if isinstance(blk, dict):
                        btype = blk.get("type")
                        if btype == "text" and blk.get("text") is not None:
                            text_parts.append(str(blk["text"]))
                        else:
                            text_parts.append(json.dumps(blk, ensure_ascii=False, indent=2))
                structured = dumped.get("structuredContent") or dumped.get("structured_content")
                if not text_parts and structured is not None:
                    text_parts.append(json.dumps(structured, ensure_ascii=False, indent=2))
                return {
                    "ok": not is_error,
                    "is_error": is_error,
                    "elapsed_ms": elapsed_ms,
                    "tool_name": tool_name,
                    "arguments": args,
                    "text": "\n\n".join(text_parts),
                    "structured_content": structured,
                    "content": blocks,
                    "request_jsonrpc": req_rpc,
                    "raw_result": dumped,
                }

        return await asyncio.wait_for(_do(), timeout=timeout)

    async def read_resource_async(self, config: dict[str, Any], uri: str, timeout: float = 20.0) -> dict[str, Any]:
        t0 = time.perf_counter()

        async def _do() -> dict[str, Any]:
            async with self._open_session(config) as session:
                res = await session.read_resource(uri)
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                dumped = _model_to_dict(res) or {}
                contents = dumped.get("contents") or []
                texts: list[str] = []
                for item in contents:
                    if isinstance(item, dict):
                        if item.get("text") is not None:
                            texts.append(str(item["text"]))
                        elif item.get("blob") is not None:
                            texts.append(f"<Binary Blob: {len(str(item['blob']))} chars base64>")
                return {
                    "ok": True,
                    "elapsed_ms": elapsed_ms,
                    "uri": uri,
                    "text": "\n\n".join(texts),
                    "contents": contents,
                    "raw_result": dumped,
                }

        return await asyncio.wait_for(_do(), timeout=timeout)

    async def get_prompt_async(
        self,
        config: dict[str, Any],
        prompt_name: str,
        arguments: Optional[dict[str, str]] = None,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        str_args = {str(k): str(v) for k, v in (arguments or {}).items() if v is not None and str(v) != ""}

        async def _do() -> dict[str, Any]:
            async with self._open_session(config) as session:
                res = await session.get_prompt(prompt_name, str_args or None)
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                dumped = _model_to_dict(res) or {}
                messages = dumped.get("messages") or []
                lines: list[str] = []
                for msg in messages:
                    if isinstance(msg, dict):
                        role = msg.get("role", "user")
                        content = msg.get("content")
                        if isinstance(content, dict) and content.get("text") is not None:
                            lines.append(f"[{role}]\n{content['text']}")
                        else:
                            lines.append(f"[{role}]\n{json.dumps(content, ensure_ascii=False, indent=2)}")
                return {
                    "ok": True,
                    "elapsed_ms": elapsed_ms,
                    "prompt_name": prompt_name,
                    "text": "\n\n".join(lines),
                    "messages": messages,
                    "raw_result": dumped,
                }

        return await asyncio.wait_for(_do(), timeout=timeout)

    def inspect_server(self, config: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
        return asyncio.run(self.inspect_server_async(config, timeout=timeout))

    def call_tool(
        self,
        config: dict[str, Any],
        tool_name: str,
        arguments: Optional[dict[str, Any]] = None,
        timeout: float = 35.0,
    ) -> dict[str, Any]:
        return asyncio.run(self.call_tool_async(config, tool_name, arguments=arguments, timeout=timeout))
