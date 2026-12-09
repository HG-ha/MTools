# -*- coding: utf-8 -*-
"""MTools 本地大模型 (GGUF / llama.cpp / stable-diffusion.cpp) MCP 工具接口。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from mcp_server.handlers import register_handler
from mcp_server.helpers import fail, ok
from mcp_server.runtime import get_config_service


def _serialize_download_task(task: Any) -> dict[str, Any]:
    return {
        "task_id": getattr(task, "task_id", ""),
        "model_id": getattr(task, "model_id", ""),
        "title": getattr(task, "title", ""),
        "state": getattr(task, "state", ""),
        "progress": round(float(getattr(task, "progress", 0.0) or 0.0), 4),
        "downloaded_bytes": int(getattr(task, "downloaded_bytes", 0) or 0),
        "total_bytes": int(getattr(task, "total_bytes", 0) or 0),
        "speed_bps": round(float(getattr(task, "speed_bps", 0.0) or 0.0), 1),
        "message": str(getattr(task, "message", "") or ""),
    }


def register(mcp) -> None:
    def mtools_local_ai(
        action: Annotated[
            Literal[
                "status",
                "list_installed",
                "model_api_spec",
                "search_official",
                "inspect_repo",
                "download_model",
                "download_status",
                "pause_download",
                "resume_download",
                "import_gguf",
                "delete_model",
                "check_model_updates",
                "load_model",
                "unload_model",
                "chat",
                "generate_image",
                "generate_video",
                "generate_audio",
                "configure_launch_params",
                "start_api_server",
                "stop_api_server",
                "configure_api_server",
                "bind_global_ai",
                "extensions_status",
                "install_extension",
            ],
            Field(
                description=(
                    "操作：status 查看引擎与开放 API 状态 / list_installed 查看本地已装模型 / "
                    "model_api_spec 查询指定已装模型支持的全部参数、GGUF特征与调用示例 / "
                    "search_official 搜索官方 GGUF 列表 / inspect_repo 探测仓库量化档位与硬件适配 / "
                    "download_model 下载量化模型 / download_status 查看下载进度 / pause_download 暂停下载 / resume_download 断点续传下载 / "
                    "import_gguf 零拷贝导入本地 GGUF / delete_model 删除已装模型 / check_model_updates 检查权重更新 / "
                    "load_model 加载模型 / unload_model 释放内存 / "
                    "chat 对话、深度思考、看图问答、文档阅读与 SVG 生成 / "
                    "generate_image 本地生图与图生图 / generate_video 本地生视频与图生视频 / "
                    "generate_audio 语音合成、零样本声音克隆与整曲音乐创作 / "
                    "configure_launch_params 配置全局或单模型启动参数 / "
                    "start_api_server 开启 OpenAI+Ollama 双协议网关 / stop_api_server 关闭网关 / "
                    "configure_api_server 配置开放网关端口、鉴权与自启动 / bind_global_ai 绑定为软件全局默认 AI / "
                    "extensions_status 查看推理引擎扩展状态 / install_extension 安装或更新二进制扩展"
                )
            ),
        ],
        model_id: Annotated[str, Field(default="", description="已安装模型 ID（留空则按能力自动匹配对应模型）")] = "",
        repo_id: Annotated[str, Field(default="", description="inspect_repo / download_model 时的仓库 ID（如 Qwen/Qwen3-0.6B-GGUF）")] = "",
        quant: Annotated[str, Field(default="", description="download_model 时的量化档位（如 Q4_K_M / Q8_0；留空自动选择硬件推荐档位）")] = "",
        source: Annotated[str, Field(default="modelscope", description="模型源：modelscope 或 huggingface")] = "modelscope",
        prompt: Annotated[str, Field(default="", description="提问内容、生图/生视频提示词、配音台词或歌词")] = "",
        negative_prompt: Annotated[str, Field(default="", description="生图/生视频反向提示词（可选）")] = "",
        image_path: Annotated[str, Field(default="", description="多模态看图问答图片路径，或生图/生视频首帧/参考图路径（多张可用英文逗号或 JSON 数组分隔，也可传给 ref_images）")] = "",
        ref_images: Annotated[str, Field(default="", description="多图参考路径列表（JSON 数组或逗号分隔路径，适用于 Flux Kontext / Flux.3 / Qwen-Image / MiniMax-H3 Ref2VA / 多图视觉问答）")] = "",
        end_image_path: Annotated[str, Field(default="", description="generate_video 首尾帧模式 (FLF2V / FL2VA) 的尾帧图片路径")] = "",
        video_path: Annotated[str, Field(default="", description="chat 视频理解路径，或 generate_video 参考视频 / 动作控制视频路径（多段可用逗号或 JSON 数组分隔）")] = "",
        audio_path: Annotated[str, Field(default="", description="chat 全模态语音输入路径，或 generate_video 参考音频 / S2V 驱动音频路径（多段可用逗号或 JSON 数组分隔）")] = "",
        doc_path: Annotated[str, Field(default="", description="chat 附加阅读的本地 PDF / DOCX / 代码文本路径（多份可用逗号或 JSON 数组分隔）")] = "",
        model_path: Annotated[str, Field(default="", description="import_gguf 时本机已有的 .gguf 文件绝对路径")] = "",
        speaker_file: Annotated[str, Field(default="", description="零样本声音克隆的参考人声 WAV/MP3 路径")] = "",
        speaker_text: Annotated[str, Field(default="", description="参考人声对应的台词文本（可选）")] = "",
        voice: Annotated[str, Field(default="", description="预置音色名（如 Kokoro 的 af_heart，或 YuE2 的 off/full）")] = "",
        language: Annotated[str, Field(default="", description="语音合成语种（如 zh / en / ja，可选）")] = "",
        music_tags: Annotated[str, Field(default="", description="音乐生成曲风/乐器/BPM 标签（如 acoustic pop, warm female vocal, 96 BPM）")] = "",
        query: Annotated[str, Field(default="", description="search_official 时的搜索关键词")] = "",
        category: Annotated[str, Field(default="all", description="模型类别：all / chat / vision / svg / image_gen / video_gen / tts / music_gen")] = "all",
        width: Annotated[int, Field(default=0, description="生图/生视频宽度（0 表示自动：生图 512，生视频 480）")] = 0,
        height: Annotated[int, Field(default=0, description="生图/生视频高度（0 表示自动：生图 512，生视频 272）")] = 0,
        duration_seconds: Annotated[float, Field(default=0.0, description="generate_video 视频秒数或 generate_audio 音乐生成秒数（3~180秒）")] = 0.0,
        video_frames: Annotated[int, Field(default=9, description="generate_video 生成帧数（未指定 duration_seconds 时生效，自动对齐模型因果步长）")] = 9,
        fps: Annotated[int, Field(default=0, description="generate_video 帧率（0 表示自动匹配模型原生帧率，如 16 或 24）")] = 0,
        steps: Annotated[int, Field(default=0, description="采样步数（0 表示自动：生图 8，生视频 10）")] = 0,
        cfg_scale: Annotated[float, Field(default=0.0, description="CFG 引导系数（0 表示使用模型最优默认）")] = 0.0,
        sampling_method: Annotated[str, Field(default="", description="生图/生视频扩散采样器（如 euler / euler_a / dpm++2m / heun / lcm，留空自动匹配）")] = "",
        strength: Annotated[float, Field(default=0.72, description="图生图重绘强度 0.05~1.0")] = 0.72,
        sample_rate: Annotated[int, Field(default=0, description="generate_audio 目标采样率 Hz（0=原生，或 16000/24000/44100/48000 及任意 8000~192000）")] = 0,
        audio_format: Annotated[str, Field(default="wav", description="generate_audio 导出格式：wav / mp3 / flac / m4a")] = "wav",
        channels: Annotated[int, Field(default=0, description="generate_audio 输出声道：0=原生 / 1=单声道 / 2=立体声")] = 0,
        speed: Annotated[float, Field(default=1.0, description="generate_audio 保调语速倍率 0.5~2.0")] = 1.0,
        seed: Annotated[int, Field(default=-1, description="随机种子（-1 表示随机）")] = -1,
        temperature: Annotated[float, Field(default=-1.0, description="采样温度（<0 表示使用模型启动参数默认）")] = -1.0,
        max_tokens: Annotated[int, Field(default=-1, description="最大生成 Token 数（chat/configure_launch_params 时 0 表示自动不限，>0 为显式上限，-1 表示保持默认）")] = -1,
        enable_thinking: Annotated[bool, Field(default=True, description="是否开启推理模型深度思考链")] = True,
        web_search: Annotated[bool, Field(default=False, description="chat 时是否开启实时联网网页搜索增强")] = False,
        enable_agent: Annotated[bool, Field(default=True, description="chat 时是否启用内置 Agent 工具编排（对话与多模态模型默认开启）")] = True,
        ctx_size: Annotated[int, Field(default=-1, description="上下文窗口大小（0 表示自动按模型原生上限，>0 如 131072/262144，-1 表示不修改）")] = -1,
        device_mode: Annotated[str, Field(default="", description="计算设备模式：auto 跟随全局设置 / gpu 强制显卡 / cpu 强制纯CPU / custom 自定义层数")] = "",
        n_gpu_layers: Annotated[int, Field(default=-999, description="GPU 卸载层数（-1 全量卸载，0 纯 CPU，-999 表示不修改）")] = -999,
        threads: Annotated[int, Field(default=-1, description="CPU 线程数（0 自动，-1 表示不修改）")] = -1,
        parallel: Annotated[int, Field(default=0, description="并发槽位数（>=1，0 表示不修改）")] = 0,
        flash_attn: Annotated[str, Field(default="", description="Flash Attention 开关：true / false（留空不修改）")] = "",
        kv_cache_type: Annotated[str, Field(default="", description="KV Cache 精度：f16 / q8_0 / q4_0（留空不修改）")] = "",
        keep_alive_minutes: Annotated[int, Field(default=-999, description="空闲自动卸载分钟数（0 常驻，-999 表示不修改）")] = -999,
        extra_args: Annotated[str, Field(default="", description="llama-server 附加启动参数（传 '__CLEAR__' 清空）")] = "",
        api_port: Annotated[int, Field(default=0, description="开放 API 网关监听端口（0 表示使用保存配置，默认 11435）")] = 0,
        allow_lan: Annotated[str, Field(default="", description="开放网关是否允许局域网访问：true / false（留空不修改）")] = "",
        api_key: Annotated[str, Field(default="", description="开放网关 Bearer API Key（传 '__CLEAR__' 清空免密，留空不修改）")] = "",
        auto_start_server: Annotated[str, Field(default="", description="启动 MTools 时自动开启本地 API 网关：true / false（留空不修改）")] = "",
        auto_load_model_id: Annotated[str, Field(default="", description="随网关自动预加载的模型 ID（传 '__CLEAR__' 清空，留空不修改）")] = "",
        ext_key: Annotated[str, Field(default="", description="install_extension 时的扩展标识：llama_cpp / sd_cpp / ffmpeg")] = "",
        backend: Annotated[str, Field(default="", description="推理引擎后端偏好：auto / metal / cuda / vulkan / cpu")] = "",
        wait: Annotated[bool, Field(default=False, description="download_model / install_extension 时是否阻塞等待完成")] = False,
    ) -> str:
        """本地 GGUF 大模型、7 大模态推理、模型市场下载与双协议开放 API 网关（llama.cpp + stable-diffusion.cpp）。"""
        try:
            from services.extension_store import get_extension_store
            from services.gguf_model_service import GgufModelService, infer_repo_capability
            from services.local_ai_api_server import LocalAiApiServer
            from services.local_ai_engine_service import LocalAiEngineService

            cfg = get_config_service()
            gguf_svc = GgufModelService.instance(cfg)
            eng_svc = LocalAiEngineService.instance(cfg)
            api_srv = LocalAiApiServer.instance(cfg)
            ext_store = get_extension_store(cfg)

            def _parse_path_list(*raw_inputs: str) -> list[str]:
                import json as _json

                out: list[str] = []
                for raw_s in raw_inputs:
                    s = (raw_s or "").strip()
                    if not s:
                        continue
                    items: list[str]
                    if s.startswith("["):
                        try:
                            parsed = _json.loads(s)
                            items = [str(x).strip() for x in parsed if str(x).strip()] if isinstance(parsed, list) else [s]
                        except Exception:
                            items = [s]
                    elif "," in s and not Path(s).exists():
                        items = [seg.strip() for seg in s.split(",") if seg.strip()]
                    else:
                        items = [s]
                    for it in items:
                        if it and it not in out:
                            out.append(it)
                return out

            def _parse_opt_bool(raw: str) -> bool | None:
                s = (raw or "").strip().lower()
                if s in ("true", "1", "yes", "on"):
                    return True
                if s in ("false", "0", "no", "off"):
                    return False
                return None

            if action == "status":
                llama_info = ext_store.inspect("llama_cpp")
                sd_info = ext_store.inspect("sd_cpp")
                return ok({
                    "hardware": gguf_svc.hardware_info(),
                    "llama_cpp": {
                        "state": llama_info.state,
                        "version": llama_info.version,
                        "backend": ext_store.get_backend_preference("llama_cpp"),
                        "running": eng_svc.is_llama_running,
                        "api_base": eng_svc.api_base_url,
                    },
                    "sd_cpp": {
                        "state": sd_info.state,
                        "version": sd_info.version,
                        "backend": ext_store.get_backend_preference("sd_cpp"),
                    },
                    "open_api_gateway": {
                        "running": api_srv.is_running,
                        "base_url": api_srv.base_url,
                        "lan_base_url": api_srv.lan_base_url,
                        "config": api_srv.get_config(),
                    },
                    "launch_params": eng_svc.get_launch_params(model_id.strip()),
                    "compute_policy": eng_svc.resolve_compute_policy(model_id.strip()),
                    "loaded_model": eng_svc.loaded_model,
                    "installed_count": len(gguf_svc.list_installed_models()),
                    "disk_usage_bytes": gguf_svc.total_disk_usage_bytes(),
                })

            if action == "extensions_status":
                items = {}
                for k in ("llama_cpp", "sd_cpp", "ffmpeg"):
                    info = ext_store.inspect(k)
                    items[k] = {
                        "state": info.state,
                        "version": info.version,
                        "latest_version": info.latest_version,
                        "update_available": info.update_available,
                        "path": str(info.path) if info.path else "",
                        "backend": ext_store.get_backend_preference(k) if k in ("llama_cpp", "sd_cpp") else "",
                        "message": info.message,
                    }
                return ok({"extensions": items})

            if action == "install_extension":
                key = (ext_key or "llama_cpp").strip()
                if key not in ("llama_cpp", "sd_cpp", "ffmpeg"):
                    return fail(f"不支持的扩展标识: {key}（可选: llama_cpp / sd_cpp / ffmpeg）")
                if backend.strip() and key in ("llama_cpp", "sd_cpp"):
                    ext_store.set_backend_preference(key, backend.strip().lower())
                ext_store.start(key)
                if wait:
                    deadline = time.monotonic() + 300.0
                    while time.monotonic() < deadline:
                        info = ext_store.inspect(key)
                        if info.state not in ("queued", "installing"):
                            break
                        time.sleep(0.2)
                info = ext_store.inspect(key)
                return ok({
                    "ext_key": key,
                    "state": info.state,
                    "version": info.version,
                    "backend": ext_store.get_backend_preference(key) if key in ("llama_cpp", "sd_cpp") else "",
                    "message": info.message,
                })

            if action == "start_api_server":
                lan_flag = _parse_opt_bool(allow_lan)
                url = api_srv.start(
                    port=api_port if api_port > 0 else None,
                    allow_lan=lan_flag,
                )
                return ok({"running": True, "base_url": url, "lan_base_url": api_srv.lan_base_url})

            if action == "stop_api_server":
                api_srv.stop()
                return ok({"running": False})

            if action == "configure_api_server":
                updates: dict[str, Any] = {}
                if api_port > 0:
                    updates["port"] = int(api_port)
                lan_flag = _parse_opt_bool(allow_lan)
                if lan_flag is not None:
                    updates["allow_lan"] = lan_flag
                if api_key == "__CLEAR__":
                    updates["api_key"] = ""
                elif api_key.strip():
                    updates["api_key"] = api_key.strip()
                auto_srv = _parse_opt_bool(auto_start_server)
                if auto_srv is not None:
                    updates["auto_start_server"] = auto_srv
                if auto_load_model_id == "__CLEAR__":
                    updates["auto_load_model_id"] = ""
                elif auto_load_model_id.strip():
                    updates["auto_load_model_id"] = auto_load_model_id.strip()
                saved = api_srv.save_config(updates) if updates else api_srv.get_config()
                return ok({
                    "running": api_srv.is_running,
                    "base_url": api_srv.base_url,
                    "config": saved,
                })

            if action == "configure_launch_params":
                lp_updates: dict[str, Any] = {}
                if ctx_size >= 0:
                    lp_updates["ctx_size"] = 0 if ctx_size == 0 else max(256, int(ctx_size))
                if max_tokens >= 0:
                    lp_updates["max_tokens"] = 0 if max_tokens == 0 else max(64, int(max_tokens))
                if device_mode.strip().lower() in ("auto", "gpu", "cpu", "custom"):
                    dm = device_mode.strip().lower()
                    lp_updates["device_mode"] = dm
                    if dm == "cpu" and n_gpu_layers == -999:
                        lp_updates["n_gpu_layers"] = 0
                    elif dm in ("auto", "gpu") and n_gpu_layers == -999:
                        lp_updates["n_gpu_layers"] = -1
                if n_gpu_layers != -999:
                    lp_updates["n_gpu_layers"] = int(n_gpu_layers)
                    if not device_mode.strip():
                        lp_updates["device_mode"] = "cpu" if int(n_gpu_layers) == 0 else ("custom" if int(n_gpu_layers) > 0 else "auto")
                if threads >= 0:
                    lp_updates["threads"] = int(threads)
                if parallel > 0:
                    lp_updates["parallel"] = int(parallel)
                fa_flag = _parse_opt_bool(flash_attn)
                if fa_flag is not None:
                    lp_updates["flash_attn"] = fa_flag
                if kv_cache_type.strip().lower() in ("f16", "q8_0", "q4_0"):
                    lp_updates["kv_cache_type"] = kv_cache_type.strip().lower()
                if temperature >= 0.0:
                    lp_updates["temperature"] = float(temperature)
                if keep_alive_minutes != -999:
                    lp_updates["keep_alive_minutes"] = max(0, int(keep_alive_minutes))
                if extra_args == "__CLEAR__":
                    lp_updates["extra_args"] = ""
                elif extra_args.strip():
                    lp_updates["extra_args"] = extra_args.strip()

                target_mid = model_id.strip()
                if target_mid:
                    cur_ov = eng_svc.get_model_override(target_mid)
                    cur_ov.update(lp_updates)
                    if extra_args == "__CLEAR__":
                        cur_ov.pop("extra_args", None)
                    eng_svc.save_model_override(target_mid, cur_ov)
                    return ok({
                        "scope": "model",
                        "model_id": target_mid,
                        "effective_params": eng_svc.get_launch_params(target_mid),
                        "override": eng_svc.get_model_override(target_mid),
                    })
                saved_lp = eng_svc.save_global_launch_params(lp_updates) if lp_updates else eng_svc.get_launch_params()
                return ok({"scope": "global", "effective_params": saved_lp})

            if action == "bind_global_ai":
                bound_url = eng_svc.bind_as_default_mtools_ai(model_id=model_id.strip())
                return ok({"api_base": bound_url, "model_id": model_id.strip() or (eng_svc.loaded_model or {}).get("id", "")})

            if action == "list_installed":
                items = gguf_svc.list_installed_models()
                if category and category != "all":
                    items = [m for m in items if m.get("capability") == category]
                return ok({"models": items, "count": len(items)})

            if action == "model_api_spec":
                spec = api_srv.get_model_api_spec(model_id.strip())
                return ok(spec)

            if action == "search_official":
                repos = gguf_svc.fetch_official_feed(category=category, query=query)
                return ok({"repos": repos, "count": len(repos)})

            if action == "inspect_repo":
                if not repo_id.strip():
                    return fail("inspect_repo 需要提供 repo_id（如 Qwen/Qwen3-0.6B-GGUF）")
                detail = gguf_svc.inspect_repo_variants(repo_id.strip(), source=source or "modelscope")
                return ok(detail)

            if action == "download_model":
                if not repo_id.strip():
                    return fail("download_model 需要提供 repo_id")
                detail = gguf_svc.inspect_repo_variants(repo_id.strip(), source=source or "modelscope")
                variants = detail.get("variants") or []
                if not variants:
                    return fail(f"仓库 {repo_id} 中未找到可用 GGUF 权重文件")
                chosen = None
                if quant.strip():
                    q_up = quant.strip().upper()
                    chosen = next((v for v in variants if str(v.get("quant", "")).upper() == q_up), None)
                    if chosen is None:
                        avail = ", ".join(str(v.get("quant")) for v in variants)
                        return fail(f"未找到量化档位 {quant}（可选: {avail}）")
                else:
                    chosen = next((v for v in variants if v.get("recommended")), None) or variants[0]

                cap = category if category != "all" else str(detail.get("capability") or infer_repo_capability(repo_id.strip()))
                task = gguf_svc.start_variant_download(
                    repo_id.strip(),
                    chosen,
                    source=str(detail.get("source") or source or "modelscope"),
                    capability=cap,
                )
                if wait:
                    deadline = time.monotonic() + 1800.0
                    while task.state in ("queued", "downloading") and time.monotonic() < deadline:
                        time.sleep(0.2)
                    if task.state == "error":
                        return fail(f"下载失败: {task.message}")
                return ok(_serialize_download_task(task))

            if action == "download_status":
                tasks = [_serialize_download_task(t) for t in gguf_svc.tasks.values()]
                if model_id.strip():
                    tasks = [t for t in tasks if t["model_id"] == model_id.strip()]
                return ok({"tasks": tasks, "count": len(tasks)})

            if action == "pause_download":
                if not model_id.strip():
                    gguf_svc.cancel_all_downloads()
                    return ok({"message": "已暂停全部下载任务"})
                gguf_svc.pause_download(model_id.strip())
                return ok({"model_id": model_id.strip(), "message": "已暂停下载（保留断点续传进度）"})

            if action == "resume_download":
                if not model_id.strip():
                    return fail("resume_download 需要提供 model_id")
                resumed = gguf_svc.resume_download(model_id.strip())
                if resumed is None:
                    return fail(f"未找到可续传的下载任务: {model_id}")
                return ok(_serialize_download_task(resumed))

            if action == "import_gguf":
                raw_p = (model_path or image_path or doc_path).strip()
                if not raw_p:
                    return fail("import_gguf 需要提供 model_path（本地 .gguf 文件路径）")
                p = Path(raw_p).expanduser().resolve()
                cap_override = category if category not in ("", "all") else None
                rec = gguf_svc.import_local_gguf(p, capability=cap_override)
                return ok({"imported": rec})

            if action == "delete_model":
                if not model_id.strip():
                    return fail("delete_model 需要提供 model_id")
                target_id = model_id.strip()
                if eng_svc.loaded_model and eng_svc.loaded_model.get("id") == target_id:
                    eng_svc.unload_model()
                removed = gguf_svc.delete_installed_model(target_id)
                if not removed:
                    return fail(f"未找到已安装模型: {target_id}")
                return ok({"deleted": target_id})

            if action == "check_model_updates":
                updated_count = gguf_svc.check_installed_updates()
                return ok({"updates_available": updated_count, "models": gguf_svc.list_installed_models()})

            if action == "unload_model":
                eng_svc.unload_model()
                return ok({"message": "已卸载模型并释放显存"})

            # ── 按请求动作智能匹配对应模态的本地模型 ──
            if action == "generate_image":
                wanted_caps: tuple[str, ...] = ("image_gen",)
            elif action == "generate_video":
                wanted_caps = ("video_gen",)
            elif action == "generate_audio":
                if music_tags.strip() or category == "music_gen":
                    wanted_caps = ("music_gen",)
                elif speaker_file.strip() or category == "tts":
                    wanted_caps = ("tts",)
                else:
                    wanted_caps = ("tts", "music_gen")
            elif action == "chat":
                if image_path.strip() or ref_images.strip() or video_path.strip() or audio_path.strip():
                    wanted_caps = ("vision",)
                elif category == "svg":
                    wanted_caps = ("svg", "chat", "vision")
                else:
                    wanted_caps = ("chat", "vision", "svg")
            else:
                wanted_caps = (
                    (category,)
                    if category and category != "all"
                    else ("chat", "vision", "svg", "image_gen", "video_gen", "tts", "music_gen")
                )

            installed = gguf_svc.list_installed_models()
            target_rec = None
            if model_id.strip():
                target_rec = gguf_svc.get_installed_model(model_id.strip())
                if not target_rec:
                    return fail(f"未找到已安装模型: {model_id}")
            elif eng_svc.loaded_model and eng_svc.loaded_model.get("capability") in wanted_caps:
                target_rec = eng_svc.loaded_model
            elif installed:
                for cap in wanted_caps:
                    target_rec = next((m for m in installed if m.get("capability") == cap), None)
                    if target_rec is not None:
                        break

            if target_rec is None:
                return fail(
                    f"本机尚未安装匹配能力 ({'/'.join(wanted_caps)}) 的 GGUF 模型，"
                    "可调用 mtools_local_ai(action='search_official') 与 download_model 下载，或在桌面端「本地模型」中安装"
                )

            if action == "load_model":
                info = eng_svc.load_model(target_rec, ctx_size=ctx_size if ctx_size >= 0 else None)
                return ok({"loaded": target_rec["id"], **info})

            if action == "chat":
                from services.gguf_model_service import is_image_to_svg_model
                from services.local_ai_engine_service import format_web_search_prompt, search_web_context

                chat_imgs = _parse_path_list(image_path, ref_images)
                chat_vids = _parse_path_list(video_path)
                chat_auds = _parse_path_list(audio_path)
                chat_docs = _parse_path_list(doc_path)
                is_img2svg = is_image_to_svg_model(target_rec)
                if is_img2svg:
                    if not chat_imgs:
                        return fail("该模型为「图转矢量 SVG」专用视觉模型，请通过 image_path 传入待矢量化的图片路径")
                elif not prompt.strip() and not chat_imgs and not chat_vids and not chat_auds and not chat_docs:
                    return fail("chat 需要提供 prompt、image_path、video_path、audio_path 或 doc_path")

                eng_svc.load_model(target_rec, ctx_size=ctx_size if ctx_size >= 0 else None)
                sources = search_web_context(prompt.strip()) if (not is_img2svg and web_search and prompt.strip()) else []
                final_prompt = format_web_search_prompt(prompt.strip(), sources) if sources else prompt
                user_msg: dict[str, Any] = {"role": "user", "content": final_prompt}
                if chat_imgs:
                    user_msg["images"] = chat_imgs
                if chat_vids:
                    user_msg["videos"] = chat_vids
                if chat_auds:
                    user_msg["audios"] = chat_auds
                if chat_docs:
                    user_msg["docs"] = chat_docs
                lp = eng_svc.get_launch_params(str(target_rec.get("id") or ""))
                if is_img2svg:
                    eff_temp = float(temperature) if temperature >= 0.0 else 0.0
                    eff_max_tok = int(max_tokens) if max_tokens >= 0 else 0
                else:
                    eff_temp = float(temperature) if temperature >= 0.0 else float(lp.get("temperature", 0.7))
                    eff_max_tok = int(max_tokens) if max_tokens >= 0 else int(lp.get("max_tokens", 4096))
                if enable_agent and str(target_rec.get("capability") or "chat") not in ("svg",):
                    from services.local_ai_agent_harness import LocalAgentHarness

                    harness = LocalAgentHarness(eng_svc, cfg)
                    res = harness.run_turn(
                        [user_msg],
                        session_id=f"mcp_{int(time.time())}",
                        temperature=eff_temp,
                        max_tokens=eff_max_tok,
                        enable_thinking=enable_thinking,
                    )
                else:
                    res = eng_svc.stream_chat_completion(
                        [user_msg],
                        temperature=eff_temp,
                        max_tokens=eff_max_tok,
                        enable_thinking=enable_thinking,
                    )
                extra_out: dict[str, Any] = {}
                if res.get("svg_code"):
                    svg_p = eng_svc.save_svg_artifact(res["svg_code"])
                    if svg_p:
                        extra_out["svg_path"] = svg_p
                return ok({"model": target_rec["title"], "model_id": target_rec["id"], "sources": sources, **extra_out, **res})

            if action == "generate_image":
                if not prompt.strip():
                    return fail("generate_image 需要提供 prompt")
                img_refs = [Path(p) for p in _parse_path_list(image_path, ref_images)]
                if width <= 0 and height <= 0 and img_refs:
                    eff_w, eff_h = 0, 0
                else:
                    eff_w = width if width > 0 else 512
                    eff_h = height if height > 0 else 512
                eff_steps = steps if steps > 0 else 6
                kw_img: dict[str, Any] = {
                    "negative_prompt": negative_prompt.strip(),
                    "width": eff_w,
                    "height": eff_h,
                    "steps": eff_steps,
                    "seed": seed,
                    "sampling_method": sampling_method.strip(),
                    "init_image": img_refs[0] if len(img_refs) == 1 else None,
                    "ref_images": img_refs if img_refs else None,
                    "strength": float(strength),
                }
                if cfg_scale > 0:
                    kw_img["cfg_scale"] = float(cfg_scale)
                res = eng_svc.generate_image(target_rec, prompt.strip(), **kw_img)
                return ok({"model": target_rec["title"], "model_id": target_rec["id"], **res})

            if action == "generate_video":
                from services.gguf_model_service import resolve_model_reference_policy

                if not prompt.strip():
                    return fail("generate_video 需要提供 prompt")
                eff_steps = steps if steps > 0 else 10
                vid_pol = resolve_model_reference_policy(target_rec)
                v_mode = str(vid_pol.get("mode") or "")
                v_imgs = [Path(p) for p in _parse_path_list(image_path, ref_images)]
                v_vids = [Path(p) for p in _parse_path_list(video_path)]
                v_auds = [Path(p) for p in _parse_path_list(audio_path, speaker_file)]
                has_v_visual_ref = bool(v_imgs or v_vids or end_image_path.strip())
                if width <= 0 and height <= 0 and has_v_visual_ref:
                    eff_w, eff_h = 0, 0
                else:
                    eff_w = width if width > 0 else 480
                    eff_h = height if height > 0 else 272
                kw_vid: dict[str, Any] = {
                    "negative_prompt": negative_prompt.strip(),
                    "width": eff_w,
                    "height": eff_h,
                    "duration_seconds": float(duration_seconds) if duration_seconds > 0 else 0.0,
                    "video_frames": 0 if duration_seconds > 0 else max(1, int(video_frames or 9)),
                    "fps": max(0, int(fps)),
                    "steps": eff_steps,
                    "seed": seed,
                    "sampling_method": sampling_method.strip(),
                    "init_image": (v_imgs[0] if (v_imgs and v_mode != "ref2va") else None),
                    "end_image": Path(end_image_path.strip()) if end_image_path.strip() else None,
                    "ref_images": (v_imgs if (v_imgs and v_mode == "ref2va") else None),
                    "ref_videos": (v_vids if (v_vids and v_mode == "ref2va") else None),
                    "ref_audios": (v_auds if (v_auds and v_mode == "ref2va") else None),
                    "driving_audio": (v_auds[0] if (v_auds and v_mode == "speech_to_video") else None),
                    "control_video": (v_vids[0] if (v_vids and v_mode == "control_video") else None),
                }
                if cfg_scale > 0:
                    kw_vid["cfg_scale"] = float(cfg_scale)
                res = eng_svc.generate_video(target_rec, prompt.strip(), **kw_vid)
                return ok({"model": target_rec["title"], "model_id": target_rec["id"], **res})

            if action == "generate_audio":
                if not prompt.strip():
                    return fail("generate_audio 需要提供 prompt（配音文本或歌词）")
                res = eng_svc.generate_audio(
                    target_rec,
                    prompt.strip(),
                    voice=voice.strip(),
                    lang=language.strip(),
                    speaker_file=Path(speaker_file.strip()) if speaker_file.strip() else None,
                    speaker_text=speaker_text.strip(),
                    music_tags=music_tags.strip(),
                    max_tokens=max(0, int(max_tokens)),
                    duration_seconds=max(0.0, float(duration_seconds)),
                    target_sample_rate=max(0, int(sample_rate)),
                    audio_format=audio_format.strip() or "wav",
                    channels=max(0, int(channels)),
                    speed=float(speed),
                    temperature=float(temperature) if temperature >= 0.0 else None,
                    seed=int(seed),
                )
                return ok({"model": target_rec["title"], "model_id": target_rec["id"], **res})

            return fail(f"未知 action: {action}")
        except Exception as exc:
            return fail(str(exc))

    mcp.tool()(mtools_local_ai)
    register_handler("mtools_local_ai", mtools_local_ai)
