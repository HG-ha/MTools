# -*- coding: utf-8 -*-
"""本地开放 API 网关与开机/启动自运行调度服务 (兼容 OpenAI /v1 与 Ollama /api 双协议)。

核心能力：
1. 固定端口本地网关（默认 11435）：支持仅本机 (127.0.0.1) 或局域网共享 (0.0.0.0)、可选 API Key 鉴权与完整 CORS 跨域头，
   可直接接入 Cursor、Claude Code、Cherry Studio、沉浸式翻译、Open WebUI、Dify 或任意 OpenAI / Ollama SDK。
2. 按需自动唤醒模型（类 Ollama 体验）：外部请求指定任意已安装模型 ID 或名称时，网关在后台自动挂载对应模型并流式转发，
   配合 LocalAiEngineService 的空闲保活计时器自动释放闲置内存。
3. 全模态标准接口：
   - GET  /v1/models               列出全部已装本地模型
   - POST /v1/chat/completions     流式 / 非流式对话与多模态识图
   - POST /v1/embeddings           文本向量嵌入转发
   - POST /v1/images/generations   调用 sd.cpp 本地文生图
   - POST /v1/audio/speech         调用 llama-tts 本地语音合成与零样本声音克隆
   - GET  /api/tags, /api/ps       兼容 Ollama 客户端模型发现与运行状态查询
   - POST /api/chat, /api/generate 兼容 Ollama 对话与生成协议
"""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import threading
import time
from typing import Any, Optional

import httpx

from services.gguf_model_service import GgufModelService
from services.local_ai_engine_service import LocalAiEngineService
from utils.lifecycle import AppLifecycleRegistry


def get_lan_ip() -> str:
    """探测本机局域网 IPv4 地址，用于开启局域网访问时展示外部连接地址。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class LocalAiApiServer:
    """全局单例本地 OpenAI + Ollama 双协议开放网关。"""

    _instance: Optional["LocalAiApiServer"] = None
    _inst_lock = threading.Lock()

    DEFAULT_CONFIG: dict[str, Any] = {
        "port": 11435,
        "allow_lan": False,
        "api_key": "",
        "auto_start_server": False,
        "auto_load_model_id": "",
    }

    @classmethod
    def instance(cls, config_service) -> "LocalAiApiServer":
        with cls._inst_lock:
            if cls._instance is None:
                cls._instance = cls(config_service)
            else:
                cls._instance.config_service = config_service
            return cls._instance

    def __init__(self, config_service) -> None:
        self.config_service = config_service
        self._lock = threading.RLock()
        self._httpd: Optional[_ReusableThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._bound_host: str = "127.0.0.1"
        self._bound_port: int = 0
        self._load_lock = threading.Lock()
        AppLifecycleRegistry.register("local_ai_api_gateway", self.stop)

    def get_config(self) -> dict[str, Any]:
        raw = self.config_service.get_config_value("local_ai_api_server", {}) or {}
        cfg = dict(self.DEFAULT_CONFIG)
        if isinstance(raw, dict):
            cfg.update({k: v for k, v in raw.items() if v is not None})
        return cfg

    def save_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        cfg = self.get_config()
        cfg.update(updates)
        self.config_service.set_config_value("local_ai_api_server", cfg)
        return cfg

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._httpd is not None and self._thread is not None and self._thread.is_alive()

    @property
    def base_url(self) -> str:
        with self._lock:
            if not self.is_running:
                cfg = self.get_config()
                return f"http://127.0.0.1:{int(cfg.get('port', 11435))}/v1"
            return f"http://127.0.0.1:{self._bound_port}/v1"

    @property
    def lan_base_url(self) -> str:
        with self._lock:
            port = self._bound_port if self.is_running else int(self.get_config().get("port", 11435))
            return f"http://{get_lan_ip()}:{port}/v1"

    def start(self, *, port: Optional[int] = None, allow_lan: Optional[bool] = None) -> str:
        cfg = self.get_config()
        target_port = int(port if port is not None else cfg.get("port", 11435))
        target_lan = bool(allow_lan if allow_lan is not None else cfg.get("allow_lan", False))
        target_host = "0.0.0.0" if target_lan else "127.0.0.1"

        with self._lock:
            if self.is_running and self._bound_port == target_port and self._bound_host == target_host:
                return self.base_url
            self.stop()

            outer = self

            class _GatewayHandler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args) -> None:
                    pass

                def _send_cors(self) -> None:
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Requested-With")

                def _send_json(self, status: int, payload: Any) -> None:
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(status)
                    self._send_cors()
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def _check_auth(self) -> bool:
                    expected_key = str(outer.get_config().get("api_key") or "").strip()
                    if not expected_key:
                        return True
                    auth = str(self.headers.get("Authorization") or "").strip()
                    token = auth[7:].strip() if auth.lower().startswith("bearer ") else auth
                    if token == expected_key:
                        return True
                    self._send_json(401, {"error": {"message": "Invalid API key", "type": "authentication_error"}})
                    return False

                def _read_json_body(self) -> dict[str, Any]:
                    length = int(self.headers.get("Content-Length") or 0)
                    if length <= 0:
                        return {}
                    raw = self.rfile.read(length)
                    return json.loads(raw.decode("utf-8", errors="replace"))

                def do_OPTIONS(self) -> None:
                    self.send_response(204)
                    self._send_cors()
                    self.send_header("Content-Length", "0")
                    self.end_headers()

                def do_GET(self) -> None:
                    path = self.path.split("?", 1)[0]
                    if path in ("/", "/health"):
                        body = b"MTools Local AI Server is running"
                        self.send_response(200)
                        self._send_cors()
                        self.send_header("Content-Type", "text/plain; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if not self._check_auth():
                        return

                    gguf = GgufModelService.instance(outer.config_service)
                    eng = LocalAiEngineService.instance(outer.config_service)
                    installed = gguf.list_installed_models()

                    if path == "/v1/models":
                        now_ts = int(time.time())
                        data = [
                            {
                                "id": m["id"],
                                "object": "model",
                                "created": now_ts,
                                "owned_by": "mtools-local",
                                "capability": m.get("capability", "chat"),
                            }
                            for m in installed
                        ]
                        self._send_json(200, {"object": "list", "data": data})
                        return

                    if path == "/api/tags":
                        models = [
                            {
                                "name": m["id"],
                                "model": m["id"],
                                "size": int(m.get("size_bytes") or 0),
                                "details": {
                                    "format": "gguf",
                                    "family": m.get("capability", "chat"),
                                    "quantization_level": m.get("quant", "GGUF"),
                                },
                            }
                            for m in installed
                        ]
                        self._send_json(200, {"models": models})
                        return

                    if path == "/api/ps":
                        loaded = eng.loaded_model
                        running = []
                        if loaded and eng.is_llama_running:
                            running.append(
                                {
                                    "name": loaded["id"],
                                    "model": loaded["id"],
                                    "size": int(loaded.get("size_bytes") or 0),
                                }
                            )
                        self._send_json(200, {"models": running})
                        return

                    self._send_json(404, {"error": {"message": f"Unknown endpoint: {path}"}})

                def do_POST(self) -> None:
                    if not self._check_auth():
                        return
                    path = self.path.split("?", 1)[0]
                    try:
                        body = self._read_json_body()
                    except Exception as exc:
                        self._send_json(400, {"error": {"message": f"Invalid JSON body: {exc}"}})
                        return

                    try:
                        if path in ("/v1/chat/completions", "/v1/embeddings"):
                            outer._handle_openai_llama_proxy(self, path, body)
                        elif path == "/v1/images/generations":
                            outer._handle_openai_image_gen(self, body)
                        elif path == "/v1/audio/speech":
                            outer._handle_openai_tts(self, body)
                        elif path in ("/api/chat", "/api/generate"):
                            outer._handle_ollama_chat_or_gen(self, path, body)
                        else:
                            self._send_json(404, {"error": {"message": f"Unknown endpoint: {path}"}})
                    except Exception as exc:
                        self._send_json(500, {"error": {"message": str(exc), "type": "local_engine_error"}})

            httpd = _ReusableThreadingHTTPServer((target_host, target_port), _GatewayHandler)
            self._httpd = httpd
            self._bound_host = target_host
            self._bound_port = int(httpd.server_address[1])
            t = threading.Thread(target=httpd.serve_forever, daemon=True, name="mtools-local-ai-api")
            t.start()
            self._thread = t
            return self.base_url

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            self._httpd = None
            self._thread = None
            self._bound_port = 0
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass

    # ── 按请求自动匹配并唤醒已安装模型 ──

    def _resolve_and_ensure_model(
        self,
        requested_model: str,
        *,
        allowed_caps: tuple[str, ...] = ("chat", "vision", "svg"),
        start_llama: bool = True,
    ) -> dict[str, Any]:
        gguf = GgufModelService.instance(self.config_service)
        eng = LocalAiEngineService.instance(self.config_service)
        installed = [m for m in gguf.list_installed_models() if str(m.get("capability") or "chat") in allowed_caps]
        if not installed:
            raise RuntimeError(f"本机尚未安装支持 {allowed_caps} 的本地模型，请先在 MTools「模型广场」下载")

        q = (requested_model or "").strip().lower()
        chosen: Optional[dict[str, Any]] = None
        if q:
            for m in installed:
                if q in (
                    str(m.get("id") or "").lower(),
                    str(m.get("repo_id") or "").lower(),
                    str(m.get("title") or "").lower(),
                ):
                    chosen = m
                    break
            if chosen is None:
                for m in installed:
                    if q in str(m.get("id") or "").lower() or q in str(m.get("title") or "").lower():
                        chosen = m
                        break

        if chosen is None:
            loaded = eng.loaded_model
            if loaded and str(loaded.get("capability") or "chat") in allowed_caps:
                chosen = loaded
            else:
                sel_id = str(self.config_service.get_config_value("local_ai_selected_model_id", "") or "")
                chosen = next((m for m in installed if m["id"] == sel_id), installed[0])

        if start_llama:
            with self._load_lock:
                eng.load_model(chosen)
        return chosen

    def _handle_openai_llama_proxy(self, handler, path: str, body: dict[str, Any]) -> None:
        eng = LocalAiEngineService.instance(self.config_service)
        rec = self._resolve_and_ensure_model(str(body.get("model") or ""), allowed_caps=("chat", "vision", "svg"), start_llama=True)
        upstream_base = eng.api_base_url
        if not upstream_base:
            raise RuntimeError("本地推理后端未就绪")

        # 如请求携带 keep_alive=0，回答完毕后立即卸载释放内存
        keep_alive = body.pop("keep_alive", None)
        upstream_url = f"{upstream_base}{path[3:]}"  # /v1/chat/completions -> /chat/completions
        is_stream = bool(body.get("stream", False)) and path == "/v1/chat/completions"

        try:
            with httpx.Client(timeout=httpx.Timeout(connect=5.0, read=180.0, write=30.0, pool=5.0)) as client:
                if is_stream:
                    with client.stream("POST", upstream_url, json=body) as resp:
                        handler.send_response(resp.status_code)
                        handler._send_cors()
                        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        handler.send_header("Cache-Control", "no-cache")
                        handler.send_header("Connection", "close")
                        handler.end_headers()
                        for chunk in resp.iter_bytes():
                            if chunk:
                                handler.wfile.write(chunk)
                                handler.wfile.flush()
                        handler.close_connection = True
                else:
                    resp = client.post(upstream_url, json=body)
                    raw_out = resp.content
                    handler.send_response(resp.status_code)
                    handler._send_cors()
                    handler.send_header("Content-Type", resp.headers.get("content-type", "application/json"))
                    handler.send_header("Content-Length", str(len(raw_out)))
                    handler.end_headers()
                    handler.wfile.write(raw_out)
        finally:
            eng._last_active_ts = time.monotonic()
            if keep_alive == 0 or str(keep_alive) == "0":
                eng.unload_model()

    def _handle_openai_image_gen(self, handler, body: dict[str, Any]) -> None:
        eng = LocalAiEngineService.instance(self.config_service)
        rec = self._resolve_and_ensure_model(str(body.get("model") or ""), allowed_caps=("image_gen",), start_llama=False)
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            handler._send_json(400, {"error": {"message": "prompt is required"}})
            return
        size_str = str(body.get("size") or "512x512").lower()
        try:
            w, h = [int(x) for x in size_str.split("x", 1)]
        except Exception:
            w, h = 512, 512
        steps = int(body.get("steps") or 6)
        res = eng.generate_image(rec, prompt, width=w, height=h, steps=steps)
        img_bytes = Path(res["image_path"]).read_bytes()
        resp_fmt = str(body.get("response_format") or "b64_json")
        item: dict[str, Any] = {"local_path": res["image_path"]}
        if resp_fmt == "b64_json":
            item["b64_json"] = base64.b64encode(img_bytes).decode("ascii")
        handler._send_json(200, {"created": int(time.time()), "data": [item]})

    def _handle_openai_tts(self, handler, body: dict[str, Any]) -> None:
        eng = LocalAiEngineService.instance(self.config_service)
        rec = self._resolve_and_ensure_model(str(body.get("model") or ""), allowed_caps=("tts", "music_gen"), start_llama=False)
        text = str(body.get("input") or body.get("prompt") or "").strip()
        if not text:
            handler._send_json(400, {"error": {"message": "input text is required"}})
            return
        voice = str(body.get("voice") or "")
        lang = str(body.get("language") or body.get("lang") or "")
        ref_audio = str(body.get("reference_audio") or body.get("speaker_file") or "").strip()
        ref_text = str(body.get("reference_text") or body.get("speaker_text") or "").strip()
        res = eng.generate_audio(
            rec,
            text,
            voice=voice,
            lang=lang,
            speaker_file=Path(ref_audio) if ref_audio else None,
            speaker_text=ref_text,
        )
        wav_bytes = Path(res["audio_path"]).read_bytes()
        handler.send_response(200)
        handler._send_cors()
        handler.send_header("Content-Type", "audio/wav")
        handler.send_header("Content-Length", str(len(wav_bytes)))
        handler.send_header("X-Local-Audio-Path", res["audio_path"])
        handler.end_headers()
        handler.wfile.write(wav_bytes)

    def _handle_ollama_chat_or_gen(self, handler, path: str, body: dict[str, Any]) -> None:
        eng = LocalAiEngineService.instance(self.config_service)
        rec = self._resolve_and_ensure_model(str(body.get("model") or ""), allowed_caps=("chat", "vision", "svg"), start_llama=True)
        if path == "/api/generate":
            messages = [{"role": "user", "content": str(body.get("prompt") or "")}]
        else:
            messages = list(body.get("messages") or [])
        res = eng.stream_chat_completion(messages, enable_thinking=bool(body.get("think", False)))
        if str(body.get("keep_alive")) == "0":
            eng.unload_model()
        payload: dict[str, Any] = {
            "model": rec["id"],
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "done": True,
        }
        if path == "/api/generate":
            payload["response"] = res["answer"]
        else:
            payload["message"] = {"role": "assistant", "content": res["answer"]}
        handler._send_json(200, payload)


def run_local_ai_startup_hooks(config_service) -> None:
    """应用启动完成后在后台异步执行：按配置自启开放 API 网关与预热常驻模型，零阻塞主界面。"""
    def _worker() -> None:
        time.sleep(0.8)
        try:
            srv = LocalAiApiServer.instance(config_service)
            cfg = srv.get_config()
            if cfg.get("auto_start_server"):
                srv.start()
            auto_model_id = str(cfg.get("auto_load_model_id") or "").strip()
            if auto_model_id:
                gguf = GgufModelService.instance(config_service)
                rec = gguf.get_installed_model(auto_model_id)
                if rec and rec.get("capability") in ("chat", "vision", "svg"):
                    LocalAiEngineService.instance(config_service).load_model(rec)
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True, name="local-ai-startup-hooks").start()
