# -*- coding: utf-8 -*-
"""零泄漏本地大模型与生图运行时引擎服务 (LocalAiEngineService)。

统一调度：
1. llama-server (llama.cpp)：驱动文本对话、深度思考 (<think> / reasoning_content)、多模态看图问答、文档解析与 SVG 生成，
   同时暴露标准本地 OpenAI 兼容接口 (/v1/chat/completions) 供本软件「文本翻译」「视频配字幕」及外部工具直接复用。
2. sd-cli (stable-diffusion.cpp)：驱动本地 GGUF 文生图与图生图 (Z-Image / FLUX / SD3.5 / SDXL)，出图完毕即刻释放显存。

防泄漏与高可靠保障：
- 所有子进程纳入独立进程组并注册到 AppLifecycleRegistry，主程序退出、卸载模型或热升级引擎时 100% 清理句柄与显存。
- 子进程管道由轻量守护线程抽干至定长 deque(maxlen=80)，杜绝长时运行管道塞满死锁或内存膨胀。
- 自动识别旧引擎遇到新架构时的 unknown model architecture 报错，抛出 EngineUpgradeRequiredError 引导一键自愈升级。
"""

from __future__ import annotations

import base64
from collections import deque
import html
import io
import json
import os
from pathlib import Path
import platform
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
import wave
import xml.etree.ElementTree as ET
from typing import Any, Callable, Optional

import httpx
from PIL import Image

from services.extension_store import get_extension_store
from utils.lifecycle import AppLifecycleRegistry


class EngineNotInstalledError(RuntimeError):
    def __init__(self, ext_key: str, message: str) -> None:
        super().__init__(message)
        self.ext_key = ext_key


class EngineUpgradeRequiredError(RuntimeError):
    def __init__(self, ext_key: str, message: str) -> None:
        super().__init__(message)
        self.ext_key = ext_key


def split_think_and_answer(raw_text: str) -> tuple[str, str]:
    """拆分模型输出中的 <think>...</think> 推理链与正式回答（兼容流式未闭合半标签）。"""
    text = raw_text or ""
    if "<think>" not in text:
        return "", text.strip()
    after_open = text.split("<think>", 1)[1]
    if "</think>" in after_open:
        think_part, ans_part = after_open.split("</think>", 1)
        return think_part.strip(), ans_part.strip()
    return after_open.strip(), ""


def extract_svg_block(text: str) -> str:
    """提取回复中的完整 <svg>...</svg> 代码片段并剔除潜在脚本标签。"""
    m = re.search(r"(<svg\b[^>]*>.*?</svg>)", text or "", flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return ""
    svg = m.group(1)
    svg = re.sub(r"<script\b[^>]*>.*?</script>", "", svg, flags=re.IGNORECASE | re.DOTALL)
    return svg.strip()


def encode_image_for_vlm(image_path: Path, *, max_side: int = 1536) -> str:
    """将本地图片缩放至合理长边并编码为 JPEG Data URI，兼顾 OCR 清晰度与视觉 Token 开销。"""
    with Image.open(image_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            rgb = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=88)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        buf.close()
    return f"data:image/jpeg;base64,{b64}"


def extract_document_text(file_path: Path, *, max_chars: int = 18000) -> str:
    """提取本地附件 (.pdf / .docx / 代码 / 文本) 的纯文本供本地大模型阅读问答。"""
    p = Path(file_path)
    ext = p.suffix.lower()
    text = ""
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(p))
        pages = [pg.extract_text() or "" for pg in reader.pages[:35]]
        text = "\n\n".join(pages)
    elif ext == ".docx":
        import mammoth
        with p.open("rb") as fh:
            res = mammoth.extract_raw_text(fh)
            text = res.value or ""
    else:
        text = p.read_text(encoding="utf-8", errors="replace")

    clean = text.strip()
    if len(clean) > max_chars:
        return clean[:max_chars] + f"\n\n...[文档较长，已截取前 {max_chars} 字]..."
    return clean


def _strip_html_to_text(raw_html: str, *, max_chars: int = 1000) -> str:
    txt = re.sub(r"<(script|style|noscript|svg|header|footer|nav)\b[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:max_chars]


def search_web_context(query: str, *, max_results: int = 5) -> list[dict[str, str]]:
    """零第三方依赖实时联网检索（必应标准 RSS XML + 维基百科兜底 + 首页正文摘要提取）。"""
    q = (query or "").strip()
    if not q:
        return []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    for endpoint in ("https://cn.bing.com/search", "https://www.bing.com/search"):
        try:
            r = httpx.get(
                endpoint,
                params={"q": q, "format": "rss"},
                headers=headers,
                timeout=4.5,
                follow_redirects=True,
            )
            if r.status_code == 200 and "<rss" in r.text:
                root = ET.fromstring(r.text)
                for item in root.findall("./channel/item"):
                    title = html.unescape((item.findtext("title") or "").strip())
                    link = (item.findtext("link") or "").strip()
                    desc = _strip_html_to_text(item.findtext("description") or "", max_chars=260)
                    if title and link and link not in seen_urls:
                        seen_urls.add(link)
                        results.append({"title": title, "url": link, "snippet": desc})
                    if len(results) >= max_results:
                        break
            if results:
                break
        except Exception:
            continue

    if not results:
        try:
            r = httpx.get(
                "https://zh.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": q, "format": "json", "utf8": "1", "srlimit": str(max_results)},
                headers=headers,
                timeout=4.0,
                follow_redirects=True,
            )
            if r.status_code == 200:
                for it in (r.json().get("query", {}).get("search") or [])[:max_results]:
                    title = str(it.get("title") or "").strip()
                    if not title:
                        continue
                    url = f"https://zh.wikipedia.org/wiki/{title}"
                    snippet = _strip_html_to_text(str(it.get("snippet") or ""), max_chars=260)
                    results.append({"title": title, "url": url, "snippet": snippet})
        except Exception:
            pass

    # 为前 2 条高相关网页补充轻量正文摘要，提升实时问答准确度
    for item in results[:2]:
        try:
            pr = httpx.get(item["url"], headers=headers, timeout=2.0, follow_redirects=True)
            if pr.status_code == 200 and "text/html" in (pr.headers.get("content-type") or "").lower():
                excerpt = _strip_html_to_text(pr.text[:65536], max_chars=750)
                if len(excerpt) > len(item["snippet"]) + 40:
                    item["excerpt"] = excerpt
        except Exception:
            continue

    return results


def format_web_search_prompt(query: str, sources: list[dict[str, str]]) -> str:
    """将联网检索结果格式化为带日期与编号引用的提示词前缀。"""
    if not sources:
        return query
    today_str = time.strftime("%Y-%m-%d")
    blocks = [f"【实时联网检索参考资料（检索日期：{today_str}）】"]
    for i, s in enumerate(sources, start=1):
        detail = s.get("excerpt") or s.get("snippet") or ""
        blocks.append(f"[{i}] 标题：{s['title']}\n链接：{s['url']}\n摘要：{detail}")
    blocks.append(
        "请优先结合上述实时联网资料准确回答用户问题；如资料与问题相关，可在关键结论处自然标注 [1]、[2] 等来源编号。\n\n"
        f"【用户问题】\n{query}"
    )
    return "\n\n".join(blocks)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _build_lib_env(bin_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    bdir = str(bin_path.parent)
    if platform.system() == "Darwin":
        env["DYLD_LIBRARY_PATH"] = f"{bdir}:{env.get('DYLD_LIBRARY_PATH', '')}".rstrip(":")
    elif platform.system() == "Linux":
        env["LD_LIBRARY_PATH"] = f"{bdir}:{env.get('LD_LIBRARY_PATH', '')}".rstrip(":")
    else:
        env["PATH"] = f"{bdir};{env.get('PATH', '')}".rstrip(";")
    return env


def _terminate_proc_tree(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            if sys.platform != "win32":
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:
                    proc.terminate()
            else:
                proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                if sys.platform != "win32":
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except Exception:
                        proc.kill()
                else:
                    proc.kill()
    except Exception:
        pass
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


class LocalAiEngineService:
    """全局单例本地 AI 推理与创作会话管理服务。"""

    _instance: Optional["LocalAiEngineService"] = None
    _inst_lock = threading.Lock()

    @classmethod
    def instance(cls, config_service) -> "LocalAiEngineService":
        with cls._inst_lock:
            if cls._instance is None:
                cls._instance = cls(config_service)
            else:
                cls._instance.config_service = config_service
            return cls._instance

    def __init__(self, config_service) -> None:
        self.config_service = config_service
        self._lock = threading.RLock()

        self._llama_proc: Optional[subprocess.Popen] = None
        self._llama_port: int = 0
        self._loaded_model: Optional[dict[str, Any]] = None
        self._loaded_signature: tuple = ()
        self._stderr_tail: deque[str] = deque(maxlen=80)
        self._active_generations: int = 0
        self._last_active_ts: float = time.monotonic()

        self._sd_proc: Optional[subprocess.Popen] = None
        self._tts_proc: Optional[subprocess.Popen] = None

        ext_store = get_extension_store(config_service)
        ext_store.register_pre_modify_hook("llama_cpp", self._release_idle_llama_for_upgrade)
        ext_store.register_pre_modify_hook("sd_cpp", self._release_idle_sd_for_upgrade)
        AppLifecycleRegistry.register("local_ai_engine_singleton", self.shutdown_all)
        threading.Thread(target=self._idle_keepalive_watchdog, daemon=True, name="local-ai-keepalive").start()

    # ── 启动参数与空闲内存释放策略 (Keep-Alive) ──

    DEFAULT_LAUNCH_PARAMS: dict[str, Any] = {
        "ctx_size": 8192,
        "n_gpu_layers": -1,
        "threads": 0,
        "parallel": 1,
        "flash_attn": True,
        "kv_cache_type": "f16",
        "temperature": 0.7,
        "extra_args": "",
        "keep_alive_minutes": 15,
    }

    def get_launch_params(self, model_id: str = "") -> dict[str, Any]:
        saved = self.config_service.get_config_value("local_ai_launch_params", {}) or {}
        merged = dict(self.DEFAULT_LAUNCH_PARAMS)
        if isinstance(saved, dict):
            merged.update({k: v for k, v in saved.items() if v is not None})
        if model_id:
            overrides_all = self.config_service.get_config_value("local_ai_model_overrides", {}) or {}
            ov = overrides_all.get(model_id) if isinstance(overrides_all, dict) else None
            if isinstance(ov, dict):
                merged.update({k: v for k, v in ov.items() if v is not None and v != ""})
        return merged

    def save_global_launch_params(self, updates: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_launch_params()
        cur.update(updates)
        self.config_service.set_config_value("local_ai_launch_params", cur)
        return cur

    def get_model_override(self, model_id: str) -> dict[str, Any]:
        all_ov = self.config_service.get_config_value("local_ai_model_overrides", {}) or {}
        return dict(all_ov.get(model_id) or {}) if isinstance(all_ov, dict) else {}

    def save_model_override(self, model_id: str, override: dict[str, Any]) -> None:
        all_ov = dict(self.config_service.get_config_value("local_ai_model_overrides", {}) or {})
        cleaned = {k: v for k, v in override.items() if v is not None and v != ""}
        if cleaned:
            all_ov[model_id] = cleaned
        else:
            all_ov.pop(model_id, None)
        self.config_service.set_config_value("local_ai_model_overrides", all_ov)

    def _idle_keepalive_watchdog(self) -> None:
        while True:
            time.sleep(20.0)
            try:
                params = self.get_launch_params()
                ka_min = int(params.get("keep_alive_minutes", 15))
                if ka_min <= 0:
                    continue
                with self._lock:
                    if (
                        self.is_llama_running
                        and self._active_generations <= 0
                        and (time.monotonic() - self._last_active_ts) >= ka_min * 60.0
                    ):
                        self.unload_model()
            except Exception:
                pass

    # ── 会话历史轻量持久化（仅存文本与图片路径，绝不缓存巨型 Base64） ──

    @property
    def _sessions_file(self) -> Path:
        d = Path(self.config_service.get_data_dir()) / "ai_studio"
        d.mkdir(parents=True, exist_ok=True)
        return d / "sessions.json"

    def load_sessions(self) -> list[dict[str, Any]]:
        p = self._sessions_file
        if not p.is_file():
            return []
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return []
            out_studio = Path(self.config_service.get_output_dir()) / "ai_studio"
            for sess in data:
                for msg in sess.get("messages") or []:
                    for path_key in ("image_path", "video_path", "audio_path"):
                        ip = str(msg.get(path_key) or "")
                        if ip and not Path(ip).is_file():
                            rebased = out_studio / Path(ip.replace("\\", "/")).name
                            if rebased.is_file():
                                msg[path_key] = str(rebased)
            return data
        except Exception:
            return []

    def save_sessions(self, sessions: list[dict[str, Any]]) -> None:
        trimmed = sessions[:40]
        p = self._sessions_file
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(trimmed, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)

    # ── 引擎状态与生命周期管理 ──

    @property
    def is_llama_running(self) -> bool:
        with self._lock:
            return self._llama_proc is not None and self._llama_proc.poll() is None

    @property
    def loaded_model(self) -> Optional[dict[str, Any]]:
        with self._lock:
            if not self.is_llama_running:
                if self._loaded_model and self._loaded_model.get("capability") in ("image_gen", "video_gen", "tts", "music_gen"):
                    return self._loaded_model
                return None
            return self._loaded_model

    @property
    def api_base_url(self) -> str:
        with self._lock:
            if self.is_llama_running and self._llama_port > 0:
                return f"http://127.0.0.1:{self._llama_port}/v1"
            return ""

    def _resolve_engine_binary(self, ext_key: str) -> Path:
        store = get_extension_store(self.config_service)
        info = store.inspect(ext_key)
        if info.state not in ("installed", "external") or not info.path:
            title = "llama.cpp" if ext_key == "llama_cpp" else "stable-diffusion.cpp"
            raise EngineNotInstalledError(ext_key, f"尚未安装 {title} 推理引擎，请点击安装后再加载模型")
        return Path(info.path)

    def _release_idle_llama_for_upgrade(self) -> None:
        with self._lock:
            if self._active_generations > 0 or (self._tts_proc is not None and self._tts_proc.poll() is None):
                raise RuntimeError("大模型正在生成内容，请先停止当前生成后再更新扩展")
            self.unload_model()

    def _release_idle_sd_for_upgrade(self) -> None:
        with self._lock:
            if self._sd_proc is not None and self._sd_proc.poll() is None:
                raise RuntimeError("正在执行生图或视频任务，请等待或取消后再更新扩展")

    def unload_model(self) -> None:
        with self._lock:
            proc = self._llama_proc
            self._llama_proc = None
            self._llama_port = 0
            self._loaded_model = None
            self._loaded_signature = ()
        _terminate_proc_tree(proc)

    def shutdown_all(self) -> None:
        with self._lock:
            lp = self._llama_proc
            sp = self._sd_proc
            tp = self._tts_proc
            self._llama_proc = None
            self._sd_proc = None
            self._tts_proc = None
            self._llama_port = 0
            self._loaded_model = None
            self._loaded_signature = ()
        _terminate_proc_tree(lp)
        _terminate_proc_tree(sp)
        _terminate_proc_tree(tp)

    def load_model(self, model_record: dict[str, Any], *, ctx_size: Optional[int] = None) -> dict[str, Any]:
        """挂载指定模型：生图/视频/语音/生曲按需单次调用；语言/多模态模型按配置参数拉起常驻 llama-server。"""
        cap = str(model_record.get("capability") or "chat")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"模型文件不存在: {model_path}")

        if cap in ("image_gen", "video_gen"):
            self._resolve_engine_binary("sd_cpp")
            self.unload_model()
            with self._lock:
                self._loaded_model = dict(model_record)
            return {"mode": cap, "status": "已就绪（生成完成后自动释放内存）"}

        if cap in ("tts", "music_gen"):
            llama_bin = self._resolve_engine_binary("llama_cpp")
            tts_bin = llama_bin.parent / ("llama-tts.exe" if sys.platform == "win32" else "llama-tts")
            if not tts_bin.is_file():
                raise EngineUpgradeRequiredError("llama_cpp", "当前 llama.cpp 版本缺少语音组件 llama-tts，请在扩展管理中点击更新")
            self.unload_model()
            with self._lock:
                self._loaded_model = dict(model_record)
            return {"mode": cap, "status": "已就绪（合成完成后自动释放内存）"}

        mid = str(model_record.get("id") or "")
        lp = self.get_launch_params(mid)
        eff_ctx = int(ctx_size) if ctx_size is not None else int(lp.get("ctx_size", 8192))
        ngl = int(lp.get("n_gpu_layers", -1))
        threads = int(lp.get("threads", 0))
        parallel = int(lp.get("parallel", 1))
        flash_attn = bool(lp.get("flash_attn", True))
        kv_type = str(lp.get("kv_cache_type") or "f16").lower()
        extra_args_str = str(lp.get("extra_args") or "").strip()

        target_sig = (mid, eff_ctx, ngl, threads, parallel, flash_attn, kv_type, extra_args_str)

        # 若当前已加载同一模型且启动参数完全一致，直接复用并刷新保活时间
        with self._lock:
            if (
                self.is_llama_running
                and self._loaded_model
                and self._loaded_signature == target_sig
            ):
                self._last_active_ts = time.monotonic()
                return {"mode": cap, "api_base": self.api_base_url, "status": "运行中"}

        llama_bin = self._resolve_engine_binary("llama_cpp")
        self.unload_model()

        port = _pick_free_port()
        ngl_val = "999" if ngl < 0 else str(ngl)
        cmd = [
            str(llama_bin),
            "-m", str(model_path),
            "--host", "127.0.0.1",
            "--port", str(port),
            "-ngl", ngl_val,
            "-c", str(max(1024, eff_ctx)),
            "-fa", "on" if flash_attn else "off",
            "--jinja",
        ]
        if threads > 0:
            cmd.extend(["-t", str(threads)])
        if parallel > 1:
            cmd.extend(["-np", str(parallel)])
        if kv_type in ("q8_0", "q4_0"):
            cmd.extend(["-ctk", kv_type, "-ctv", kv_type])
        mmproj = str(model_record.get("mmproj_path") or "").strip()
        if mmproj and Path(mmproj).is_file():
            cmd.extend(["--mmproj", mmproj])
        if extra_args_str:
            try:
                cmd.extend(shlex.split(extra_args_str))
            except Exception:
                pass

        self._stderr_tail.clear()
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.PIPE,
            "env": _build_lib_env(llama_bin),
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
        if sys.platform != "win32":
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)

        def _drain_stderr(p: subprocess.Popen) -> None:
            try:
                if p.stderr is not None:
                    for raw_line in iter(p.stderr.readline, b""):
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if line:
                            self._stderr_tail.append(line)
            except Exception:
                pass
            finally:
                if p.stderr is not None:
                    try:
                        p.stderr.close()
                    except Exception:
                        pass

        threading.Thread(target=_drain_stderr, args=(proc,), daemon=True, name="llama-stderr-drain").start()

        # 轮询 /health 等待模型加载进显存/内存（最大等待 90s 支持超大 MoE 模型冷启动）
        health_url = f"http://127.0.0.1:{port}/health"
        deadline = time.monotonic() + 90.0
        with httpx.Client(timeout=1.5) as client:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    err_log = "\n".join(list(self._stderr_tail)[-10:])
                    _terminate_proc_tree(proc)
                    low_err = err_log.lower()
                    if any(k in low_err for k in ("unknown model architecture", "arch not supported", "error loading model")):
                        raise EngineUpgradeRequiredError(
                            "llama_cpp",
                            f"当前模型架构较新，现有 llama.cpp 引擎尚不支持，请点击一键更新引擎后再试。\n详情：{err_log[-220:]}",
                        )
                    raise RuntimeError(f"启动 llama-server 失败:\n{err_log[-300:] or '进程异常退出'}")
                try:
                    r = client.get(health_url)
                    if r.status_code == 200:
                        with self._lock:
                            self._llama_proc = proc
                            self._llama_port = port
                            self._loaded_model = dict(model_record)
                            self._loaded_signature = target_sig
                            self._last_active_ts = time.monotonic()
                        return {"mode": cap, "api_base": f"http://127.0.0.1:{port}/v1", "status": "运行中"}
                except Exception:
                    pass
                time.sleep(0.25)

        _terminate_proc_tree(proc)
        raise TimeoutError("加载大模型超时（超过 90 秒未就绪），请检查模型完整性或可用内存")

    # ── 流式对话 / 思考 / 看图问答 / 文档分析 / SVG 生成 ──

    def stream_chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        enable_thinking: bool = True,
        cancel_event: Optional[threading.Event] = None,
        on_chunk: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        base = self.api_base_url
        if not base:
            raise RuntimeError("尚未加载对话模型，请先在上方选择或下载一款模型")

        # 组装标准 OpenAI 多模态消息结构
        wire_messages: list[dict[str, Any]] = []
        for idx, m in enumerate(messages):
            role = m.get("role", "user")
            raw_content = m.get("content")
            if isinstance(raw_content, list):
                wire_messages.append({"role": role, "content": raw_content})
                continue
            text = str(raw_content or "")
            if idx == len(messages) - 1 and role == "user" and not enable_thinking:
                # 兼容 Qwen3/3.5/4 非思考开关指令
                if "/no_think" not in text:
                    text = f"{text}\n/no_think"

            img_paths = [Path(p) for p in (m.get("images") or []) if Path(p).is_file()]
            doc_paths = [Path(p) for p in (m.get("docs") or []) if Path(p).is_file()]
            if doc_paths:
                doc_blocks = []
                for dp in doc_paths:
                    try:
                        doc_blocks.append(f"【参考文档：{dp.name}】\n{extract_document_text(dp)}")
                    except Exception as exc:
                        doc_blocks.append(f"【文档 {dp.name} 解析失败: {exc}】")
                text = "\n\n".join(doc_blocks) + ("\n\n" + text if text else "")

            if img_paths:
                parts: list[dict[str, Any]] = [
                    {"type": "image_url", "image_url": {"url": encode_image_for_vlm(ip)}}
                    for ip in img_paths
                ]
                parts.append({"type": "text", "text": text or "请详细分析这张图片。"})
                wire_messages.append({"role": role, "content": parts})
            else:
                wire_messages.append({"role": role, "content": text})

        payload = {
            "model": (self._loaded_model or {}).get("title", "local-gguf"),
            "messages": wire_messages,
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
            "stream": True,
        }

        t0 = time.perf_counter()
        ttft_ms = 0.0
        token_chunks = 0
        reasoning_buf: list[str] = []
        content_buf: list[str] = []

        with self._lock:
            self._active_generations += 1
            self._last_active_ts = time.monotonic()
        try:
            with httpx.Client(timeout=httpx.Timeout(connect=5.0, read=120.0, write=15.0, pool=5.0)) as client:
                with client.stream("POST", f"{base}/chat/completions", json=payload) as resp:
                    if resp.status_code >= 400:
                        err_body = resp.read().decode("utf-8", errors="replace")[:400]
                        raise RuntimeError(f"本地推理请求异常 ({resp.status_code}): {err_body}")
                    for raw_line in resp.iter_lines():
                        if cancel_event and cancel_event.is_set():
                            break
                        line = raw_line.strip()
                        if not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            pkt = json.loads(data_str)
                        except Exception:
                            continue
                        choices = pkt.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        r_tok = delta.get("reasoning_content") or ""
                        c_tok = delta.get("content") or ""
                        if not r_tok and not c_tok:
                            continue
                        if ttft_ms == 0.0:
                            ttft_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                        token_chunks += 1
                        if r_tok:
                            reasoning_buf.append(r_tok)
                        if c_tok:
                            content_buf.append(c_tok)

                        joined_content = "".join(content_buf)
                        inline_think, clean_ans = split_think_and_answer(joined_content)
                        full_think = ("\n".join(filter(None, ["".join(reasoning_buf).strip(), inline_think]))).strip()
                        elapsed = max(0.05, time.perf_counter() - t0)
                        tps = round(token_chunks / elapsed, 1)
                        if on_chunk:
                            on_chunk({
                                "thinking": full_think,
                                "answer": clean_ans if ("<think>" in joined_content) else joined_content,
                                "ttft_ms": ttft_ms,
                                "tps": tps,
                            })
        finally:
            with self._lock:
                self._active_generations = max(0, self._active_generations - 1)

        joined_final = "".join(content_buf)
        inline_think, clean_ans = split_think_and_answer(joined_final)
        final_think = ("\n".join(filter(None, ["".join(reasoning_buf).strip(), inline_think]))).strip()
        final_ans = clean_ans if ("<think>" in joined_final) else joined_final
        elapsed = max(0.05, time.perf_counter() - t0)
        return {
            "thinking": final_think,
            "answer": final_ans,
            "svg_code": extract_svg_block(final_ans),
            "ttft_ms": ttft_ms,
            "tps": round(token_chunks / elapsed, 1),
            "tokens": token_chunks,
        }

    # ── 本地 GGUF 文生图 / 图生图 (stable-diffusion.cpp) ──

    def generate_image(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        negative_prompt: str = "",
        width: int = 768,
        height: int = 768,
        steps: int = 8,
        cfg_scale: float = 1.5,
        seed: int = -1,
        init_image: Optional[Path] = None,
        strength: float = 0.72,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        sd_bin = self._resolve_engine_binary("sd_cpp")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"生图模型文件不存在: {model_path}")

        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        actual_seed = seed if seed >= 0 else random.randint(1, 2_147_483_647)
        out_path = out_dir / f"gen_{int(time.time())}_{actual_seed}.png"

        # 识别 Flux / Z-Image 等 DiT 架构及配套 VAE / 编码器权重
        low_name = model_path.name.lower()
        vae_path = str(model_record.get("vae_path") or "").strip()
        te_path = str(model_record.get("te_path") or "").strip()
        te_kind = str(model_record.get("te_kind") or "llm").strip()
        has_split_aux = bool((vae_path and Path(vae_path).is_file()) or (te_path and Path(te_path).is_file()))
        model_flag = (
            "--diffusion-model"
            if (has_split_aux or any(k in low_name for k in ("flux", "z-image", "z_image", "sd3")))
            else "-m"
        )

        # 对 SD-Turbo / SDXL-Turbo 蒸馏模型自动匹配最优低 CFG 与采样器，避免高 CFG 过曝糊图
        eff_cfg = 1.0 if "turbo" in low_name and "z-image" not in low_name and "z_image" not in low_name else cfg_scale
        eff_steps = min(int(steps), 4) if ("sd_turbo" in low_name or "sd-turbo" in low_name) and int(steps) == 8 else int(steps)

        def _build_cmd(flag: str) -> list[str]:
            c = [
                str(sd_bin),
                "-M", "img_gen",
                flag, str(model_path),
                "-p", prompt,
                "-W", str(int(width)),
                "-H", str(int(height)),
                "--steps", str(eff_steps),
                "--cfg-scale", f"{eff_cfg:.2f}",
                "-s", str(actual_seed),
                "-o", str(out_path),
            ]
            if "lcm" in low_name:
                c.extend(["--sampling-method", "lcm"])
            elif "sd_turbo" in low_name or "sd-turbo" in low_name:
                c.extend(["--sampling-method", "euler_a"])
            if flag == "--diffusion-model":
                if vae_path and Path(vae_path).is_file():
                    c.extend(["--vae", vae_path])
                if te_path and Path(te_path).is_file():
                    c.extend([f"--{te_kind or 'llm'}", te_path])
            if negative_prompt.strip():
                c.extend(["-n", negative_prompt.strip()])
            if init_image and Path(init_image).is_file():
                c.extend(["-i", str(init_image), "--strength", f"{strength:.2f}"])
            return c

        t0 = time.perf_counter()
        step_re = re.compile(r"\b(\d+)\s*/\s*(\d+)\b")

        for attempt_idx, m_flag in enumerate(dict.fromkeys([model_flag, "-m"])):
            cmd = _build_cmd(m_flag)
            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "env": _build_lib_env(sd_bin),
                "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
            }
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True

            proc = subprocess.Popen(cmd, **popen_kwargs)
            with self._lock:
                self._sd_proc = proc

            tail_logs: deque[str] = deque(maxlen=40)
            try:
                if proc.stdout is not None:
                    buf = ""
                    while True:
                        if cancel_event and cancel_event.is_set():
                            _terminate_proc_tree(proc)
                            raise InterruptedError("已取消生图任务")
                        ch = proc.stdout.read(64)
                        if not ch:
                            break
                        txt = ch.decode("utf-8", errors="replace")
                        buf += txt
                        for seg in re.split(r"[\r\n]+", buf):
                            if seg.strip():
                                tail_logs.append(seg.strip())
                                ms = step_re.search(seg)
                                if ms and on_progress:
                                    cur_s, tot_s = int(ms.group(1)), max(1, int(ms.group(2)))
                                    if tot_s <= max(steps * 2, 100):
                                        on_progress(min(0.96, cur_s / tot_s), f"正在采样生成 {cur_s}/{tot_s} 步…")
                        if "\n" in buf or "\r" in buf:
                            buf = re.split(r"[\r\n]+", buf)[-1]
                proc.wait(timeout=5.0)
            finally:
                with self._lock:
                    if self._sd_proc is proc:
                        self._sd_proc = None
                _terminate_proc_tree(proc)

            if out_path.is_file() and out_path.stat().st_size > 0:
                elapsed_s = round(time.perf_counter() - t0, 2)
                return {
                    "image_path": str(out_path),
                    "width": width,
                    "height": height,
                    "steps": steps,
                    "seed": actual_seed,
                    "elapsed_s": elapsed_s,
                }
            if attempt_idx == 0 and m_flag != "-m":
                continue
            err_summary = "\n".join(list(tail_logs)[-8:])
            raise RuntimeError(f"生图执行失败:\n{err_summary or '未生成输出图片'}")

        raise RuntimeError("生图执行失败")

    # ── 本地 GGUF 文生视频 / 图生视频 (stable-diffusion.cpp -M vid_gen) ──

    def generate_video(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        negative_prompt: str = "",
        width: int = 832,
        height: int = 480,
        video_frames: int = 17,
        steps: int = 15,
        cfg_scale: float = 5.0,
        seed: int = -1,
        init_image: Optional[Path] = None,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        sd_bin = self._resolve_engine_binary("sd_cpp")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"视频模型文件不存在: {model_path}")

        # 为视频生成腾出充足内存
        self.unload_model()

        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        actual_seed = seed if seed >= 0 else random.randint(1, 2_147_483_647)

        # 检测本机或扩展管理中的 ffmpeg，存在则直接输出 .mp4，否则输出动态 .webp
        ext_store = get_extension_store(self.config_service)
        ff_info = ext_store.inspect("ffmpeg")
        ffmpeg_bin_dir = str(Path(ff_info.path).parent) if (ff_info.state in ("installed", "external") and ff_info.path) else ""
        has_ffmpeg = bool(ffmpeg_bin_dir or shutil.which("ffmpeg"))
        out_ext = ".mp4" if has_ffmpeg else ".webp"
        out_path = out_dir / f"vid_{int(time.time())}_{actual_seed}{out_ext}"

        vae_path = str(model_record.get("vae_path") or "").strip()
        te_path = str(model_record.get("te_path") or "").strip()
        te_kind = str(model_record.get("te_kind") or "t5xxl").strip()
        has_split = bool((vae_path and Path(vae_path).is_file()) or (te_path and Path(te_path).is_file()))

        cmd = [
            str(sd_bin),
            "-M", "vid_gen",
            "--diffusion-model" if has_split else "-m", str(model_path),
            "-p", prompt,
            "-W", str(int(width)),
            "-H", str(int(height)),
            "--video-frames", str(int(video_frames)),
            "--steps", str(int(steps)),
            "--cfg-scale", f"{cfg_scale:.2f}",
            "--sampling-method", "euler",
            "-s", str(actual_seed),
            "-o", str(out_path),
        ]
        # 512x512 以下免分块避免 3D CausalConv3D 重复重叠计算；高分辨率采用 512 分块 + 0.25 重叠兼顾显存与速度
        if int(width) * int(height) > 512 * 512:
            cmd.extend(["--vae-tiling", "--vae-tile-size", "512x512", "--vae-tile-overlap", "0.25"])
        if "wan" in model_path.name.lower():
            cmd.extend(["--flow-shift", "3.0"])
        if vae_path and Path(vae_path).is_file():
            cmd.extend(["--vae", vae_path])
        if te_path and Path(te_path).is_file():
            cmd.extend([f"--{te_kind or 't5xxl'}", te_path])
        if negative_prompt.strip():
            cmd.extend(["-n", negative_prompt.strip()])
        if init_image and Path(init_image).is_file():
            cmd.extend(["-i", str(init_image)])

        env = _build_lib_env(sd_bin)
        if ffmpeg_bin_dir:
            sep = ";" if sys.platform == "win32" else ":"
            env["PATH"] = f"{ffmpeg_bin_dir}{sep}{env.get('PATH', '')}"

        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "env": env,
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
        if sys.platform != "win32":
            popen_kwargs["start_new_session"] = True

        t0 = time.perf_counter()
        step_re = re.compile(r"\b(\d+)\s*/\s*(\d+)\b")
        proc = subprocess.Popen(cmd, **popen_kwargs)
        with self._lock:
            self._sd_proc = proc

        tail_logs: deque[str] = deque(maxlen=50)
        sampling_done = False
        try:
            if proc.stdout is not None:
                buf = ""
                while True:
                    if cancel_event and cancel_event.is_set():
                        _terminate_proc_tree(proc)
                        raise InterruptedError("已取消视频生成")
                    ch = proc.stdout.read(64)
                    if not ch:
                        break
                    buf += ch.decode("utf-8", errors="replace")
                    for seg in re.split(r"[\r\n]+", buf):
                        if seg.strip():
                            tail_logs.append(seg.strip())
                            ms = step_re.search(seg)
                            if ms and on_progress:
                                cur_s, tot_s = int(ms.group(1)), max(1, int(ms.group(2)))
                                if not sampling_done and tot_s == int(steps):
                                    on_progress(min(0.76, 0.05 + 0.71 * (cur_s / tot_s)), f"正在合成视频潜空间（第 {cur_s}/{tot_s} 步）…")
                                    if cur_s >= tot_s:
                                        sampling_done = True
                                elif sampling_done and tot_s <= 64:
                                    on_progress(min(0.97, 0.78 + 0.19 * (cur_s / tot_s)), f"正在解码视频画面（分块 {cur_s}/{tot_s}）…")
                    if "\n" in buf or "\r" in buf:
                        buf = re.split(r"[\r\n]+", buf)[-1]
            proc.wait(timeout=10.0)
        finally:
            with self._lock:
                if self._sd_proc is proc:
                    self._sd_proc = None
            _terminate_proc_tree(proc)

        if out_path.is_file() and out_path.stat().st_size > 0:
            return {
                "video_path": str(out_path),
                "width": width,
                "height": height,
                "frames": video_frames,
                "elapsed_s": round(time.perf_counter() - t0, 1),
            }
        err_summary = "\n".join(list(tail_logs)[-8:])
        raise RuntimeError(f"视频生成失败:\n{err_summary or '未生成输出视频文件'}")

    # ── 本地 GGUF 语音合成、零样本声音克隆与 AI 音乐生成 (llama-tts) ──

    def generate_audio(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        voice: str = "",
        lang: str = "",
        speaker_file: Optional[Path] = None,
        speaker_text: str = "",
        music_tags: str = "",
        max_tokens: int = 0,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        llama_bin = self._resolve_engine_binary("llama_cpp")
        tts_bin = llama_bin.parent / ("llama-tts.exe" if sys.platform == "win32" else "llama-tts")
        if not tts_bin.is_file():
            raise EngineUpgradeRequiredError("llama_cpp", "当前 llama.cpp 版本尚未包含 llama-tts，请在扩展管理中点击更新")

        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"语音/音乐模型文件不存在: {model_path}")

        cap = str(model_record.get("capability") or "tts")
        low_id = f"{model_record.get('id', '')} {model_path.name}".lower()

        # 大尺寸音乐模型生成前释放常驻对话模型，避免争抢内存
        if cap == "music_gen":
            self.unload_model()

        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        prefix = "music" if cap == "music_gen" else ("clone" if speaker_file else "tts")
        out_wav = out_dir / f"{prefix}_{int(time.time())}_{random.randint(1000, 9999)}.wav"

        final_prompt = prompt.strip()
        if cap == "music_gen" and "[tags]" not in final_prompt.lower():
            tags_line = music_tags.strip() or "Genre: acoustic pop, warm melody, stereo studio quality, 96 BPM"
            final_prompt = f"[Tags]\n{tags_line}\n[Lyrics]\n{final_prompt}"

        cmd = [str(tts_bin), "-m", str(model_path)]
        mmproj = str(model_record.get("mmproj_path") or "").strip()
        if mmproj and Path(mmproj).is_file():
            cmd.extend(["-mm", mmproj])

        cmd.extend(["-ngl", "999", "-p", final_prompt, "--output", str(out_wav)])

        if cap == "music_gen":
            # YuE2 要求保留模型内置默认上下文长度 (24576)，不可人为缩减 -c；MiniMax-Music3 默认 10240 亦足够
            if "yue2" in low_id and not voice.strip():
                # off 模式直接生成音频编码，显著缩短首段音乐等待时间；用户亦可显式填写 full/melody
                cmd.extend(["--tts-voice", "off"])
            elif voice.strip():
                cmd.extend(["--tts-voice", voice.strip()])
            cmd.extend(["-n", str(max_tokens if max_tokens > 0 else 300)])
        else:
            # 限制语音合成上下文窗口至 2048，避免模型默认超大上下文耗尽 GPU Metal/CUDA 显存缓冲
            cmd.extend(["-c", "2048"])
            if max_tokens > 0:
                cmd.extend(["-n", str(max_tokens)])
            if speaker_file and Path(speaker_file).is_file():
                cmd.extend(["--tts-speaker-file", str(speaker_file)])
                if speaker_text.strip() and any(k in low_id for k in ("qwen", "s2-pro", "fish", "drama")):
                    cmd.extend(["--tts-speaker-text", speaker_text.strip()])
            elif voice.strip():
                cmd.extend(["--tts-voice", voice.strip()])

            if lang.strip() and any(k in low_id for k in ("qwen", "chatterbox", "lfm", "zonos")):
                cmd.extend(["--tts-lang", lang.strip()])

        if on_progress:
            on_progress(
                0.25,
                "正在合成完整音乐轨道…" if cap == "music_gen"
                else ("正在提取参考音色并克隆合成语音…" if speaker_file else "正在合成自然语音…"),
            )

        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "env": _build_lib_env(tts_bin),
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
        if sys.platform != "win32":
            popen_kwargs["start_new_session"] = True

        t0 = time.perf_counter()
        proc = subprocess.Popen(cmd, **popen_kwargs)
        with self._lock:
            self._tts_proc = proc

        tail_logs: deque[str] = deque(maxlen=45)
        try:
            if proc.stdout is not None:
                for raw_line in iter(proc.stdout.readline, b""):
                    if cancel_event and cancel_event.is_set():
                        _terminate_proc_tree(proc)
                        raise InterruptedError("已取消音频生成")
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line:
                        tail_logs.append(line)
            proc.wait(timeout=10.0)
        finally:
            with self._lock:
                if self._tts_proc is proc:
                    self._tts_proc = None
            _terminate_proc_tree(proc)

        if out_wav.is_file() and out_wav.stat().st_size > 128:
            duration_s = 0.0
            sample_rate = 24000
            try:
                with wave.open(str(out_wav), "rb") as wf:
                    sample_rate = wf.getframerate() or 24000
                    duration_s = round(wf.getnframes() / float(sample_rate), 2)
            except Exception:
                pass
            return {
                "audio_path": str(out_wav),
                "duration_s": duration_s,
                "sample_rate": sample_rate,
                "cloned": bool(speaker_file and Path(speaker_file).is_file()),
                "elapsed_s": round(time.perf_counter() - t0, 2),
            }

        err_summary = "\n".join(list(tail_logs)[-10:])
        low_err = err_summary.lower()
        if any(k in low_err for k in ("unknown model architecture", "arch not supported")):
            raise EngineUpgradeRequiredError("llama_cpp", f"该音频模型需要更新版 llama.cpp 引擎：\n{err_summary[-200:]}")
        raise RuntimeError(f"音频生成未完成:\n{err_summary[-320:] or '未生成有效音频文件'}")

    @staticmethod
    def play_local_media(file_path: str) -> None:
        """调用系统原生播放器快速试听音频或预览生成的视频。"""
        p = Path(file_path)
        if not p.is_file():
            return
        if sys.platform == "darwin":
            if p.suffix.lower() == ".wav":
                subprocess.Popen(["afplay", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform == "win32":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ── 一键接管全软件 AI 翻译与视频字幕润色 ──

    def bind_as_default_mtools_ai(self, *, model_id: str = "") -> str:
        from services.local_ai_api_server import LocalAiApiServer

        api_srv = LocalAiApiServer.instance(self.config_service)
        if api_srv.is_running:
            base = api_srv.base_url
            api_key = str(api_srv.get_config().get("api_key") or "").strip() or "local-gguf"
        else:
            base = self.api_base_url
            api_key = "local-gguf"
        if not base:
            raise RuntimeError("请先加载一款对话大模型或开启本地 API 服务，再绑定为全局本地 AI")
        model_name = model_id or (self._loaded_model or {}).get("id") or (self._loaded_model or {}).get("title", "local-gguf")
        cs = self.config_service
        cs.set_config_value("ai_translate_base_url", base)
        cs.set_config_value("ai_translate_api_key", api_key)
        cs.set_config_value("ai_translate_model", model_name)

        cs.set_config_value("video_subtitle_use_ai_fix", True)
        cs.set_config_value("video_subtitle_ai_fix_base_url", base)
        cs.set_config_value("video_subtitle_ai_fix_api_key", api_key)
        cs.set_config_value("video_subtitle_ai_fix_model", model_name)
        return base
