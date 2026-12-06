# -*- coding: utf-8 -*-
"""MTools 本地大模型 (GGUF / llama.cpp / stable-diffusion.cpp) MCP 工具接口。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from mcp_server.handlers import register_handler
from mcp_server.helpers import fail, ok
from mcp_server.runtime import get_config_service


def register(mcp) -> None:
    def mtools_local_ai(
        action: Annotated[
            Literal[
                "status",
                "list_installed",
                "search_official",
                "load_model",
                "unload_model",
                "chat",
                "generate_image",
                "generate_video",
                "generate_audio",
                "start_api_server",
                "stop_api_server",
            ],
            Field(
                description=(
                    "操作：status 查看引擎与开放 API 状态 / list_installed 查看本地已装模型 / "
                    "search_official 搜索官方 GGUF 列表 / load_model 加载模型 / unload_model 释放内存 / "
                    "chat 对话与识图 / generate_image 本地生图 / generate_video 本地生视频 / "
                    "generate_audio 语音合成、声音克隆与音乐生成 / start_api_server 开启本地 API 网关 / stop_api_server 关闭网关"
                )
            ),
        ],
        model_id: Annotated[str, Field(default="", description="已安装模型的 ID（留空则自动选用匹配能力的模型）")] = "",
        prompt: Annotated[str, Field(default="", description="提问内容、生图/生视频提示词、配音台词或歌词")] = "",
        image_path: Annotated[str, Field(default="", description="多模态看图问答图片路径或生图/生视频参考图路径")] = "",
        doc_path: Annotated[str, Field(default="", description="附加阅读的本地 PDF / DOCX / 文本路径")] = "",
        speaker_file: Annotated[str, Field(default="", description="零样本声音克隆的参考人声 WAV/MP3 路径")] = "",
        speaker_text: Annotated[str, Field(default="", description="参考人声对应的台词文本（可选）")] = "",
        voice: Annotated[str, Field(default="", description="预置音色名称（如 Kokoro 的 af_heart）")] = "",
        query: Annotated[str, Field(default="", description="search_official 时的搜索关键词")] = "",
        category: Annotated[str, Field(default="all", description="模型类别：all / chat / vision / image_gen / video_gen / tts / music_gen / svg")] = "all",
        width: Annotated[int, Field(default=512, description="生图/生视频宽度（像素）")] = 512,
        height: Annotated[int, Field(default=512, description="生图/生视频高度（像素）")] = 512,
        steps: Annotated[int, Field(default=6, description="生图/生视频采样步数")] = 6,
        enable_thinking: Annotated[bool, Field(default=True, description="是否开启推理模型深度思考链")] = True,
        web_search: Annotated[bool, Field(default=False, description="chat 时是否开启实时联网网页搜索增强")] = False,
        api_port: Annotated[int, Field(default=0, description="start_api_server 时的监听端口（0 则使用保存设置，默认 11435）")] = 0,
    ) -> str:
        """本地 GGUF 大模型与多模态生图服务（llama.cpp + stable-diffusion.cpp）。"""
        try:
            from services.extension_store import get_extension_store
            from services.gguf_model_service import GgufModelService
            from services.local_ai_api_server import LocalAiApiServer
            from services.local_ai_engine_service import LocalAiEngineService

            cfg = get_config_service()
            gguf_svc = GgufModelService.instance(cfg)
            eng_svc = LocalAiEngineService.instance(cfg)
            api_srv = LocalAiApiServer.instance(cfg)
            ext_store = get_extension_store(cfg)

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
                        "config": api_srv.get_config(),
                    },
                    "launch_params": eng_svc.get_launch_params(),
                    "loaded_model": eng_svc.loaded_model,
                    "installed_count": len(gguf_svc.list_installed_models()),
                })

            if action == "start_api_server":
                url = api_srv.start(port=api_port if api_port > 0 else None)
                return ok({"running": True, "base_url": url})

            if action == "stop_api_server":
                api_srv.stop()
                return ok({"running": False})

            if action == "list_installed":
                items = gguf_svc.list_installed_models()
                return ok({"models": items, "count": len(items)})

            if action == "search_official":
                repos = gguf_svc.fetch_official_feed(category=category, query=query)
                return ok({"repos": repos, "count": len(repos)})

            if action == "unload_model":
                eng_svc.unload_model()
                return ok({"message": "已卸载模型并释放显存"})

            # 解析目标模型
            installed = gguf_svc.list_installed_models()
            target_rec = None
            if model_id.strip():
                target_rec = gguf_svc.get_installed_model(model_id.strip())
                if not target_rec:
                    return fail(f"未找到已安装模型: {model_id}")
            elif eng_svc.loaded_model:
                target_rec = eng_svc.loaded_model
            elif installed:
                cap_map = {
                    "generate_image": ("image_gen",),
                    "generate_video": ("video_gen",),
                    "generate_audio": ("tts", "music_gen"),
                }
                wanted_caps = cap_map.get(action, ("chat", "vision", "svg"))
                target_rec = next((m for m in installed if m.get("capability") in wanted_caps), None)

            if target_rec is None:
                return fail("本机尚未安装匹配的 GGUF 模型，请先在 MTools「本地模型 -> 官方模型市场」下载")

            if action == "load_model":
                info = eng_svc.load_model(target_rec)
                return ok({"loaded": target_rec["id"], **info})

            if action == "chat":
                if not prompt.strip() and not image_path.strip() and not doc_path.strip():
                    return fail("chat 需要提供 prompt、image_path 或 doc_path")
                from services.local_ai_engine_service import format_web_search_prompt, search_web_context

                eng_svc.load_model(target_rec)
                sources = search_web_context(prompt.strip()) if (web_search and prompt.strip()) else []
                final_prompt = format_web_search_prompt(prompt.strip(), sources) if sources else prompt
                user_msg: dict = {"role": "user", "content": final_prompt}
                if image_path.strip():
                    user_msg["images"] = [image_path.strip()]
                if doc_path.strip():
                    user_msg["docs"] = [doc_path.strip()]
                res = eng_svc.stream_chat_completion([user_msg], enable_thinking=enable_thinking)
                return ok({"model": target_rec["title"], "sources": sources, **res})

            if action == "generate_image":
                if not prompt.strip():
                    return fail("generate_image 需要提供 prompt")
                res = eng_svc.generate_image(
                    target_rec,
                    prompt.strip(),
                    width=width,
                    height=height,
                    steps=steps,
                    init_image=Path(image_path.strip()) if image_path.strip() else None,
                )
                return ok({"model": target_rec["title"], **res})

            if action == "generate_video":
                if not prompt.strip():
                    return fail("generate_video 需要提供 prompt")
                res = eng_svc.generate_video(
                    target_rec,
                    prompt.strip(),
                    width=width,
                    height=height,
                    steps=steps,
                    init_image=Path(image_path.strip()) if image_path.strip() else None,
                )
                return ok({"model": target_rec["title"], **res})

            if action == "generate_audio":
                if not prompt.strip():
                    return fail("generate_audio 需要提供 prompt（配音文本或歌词）")
                res = eng_svc.generate_audio(
                    target_rec,
                    prompt.strip(),
                    voice=voice.strip(),
                    speaker_file=Path(speaker_file.strip()) if speaker_file.strip() else None,
                    speaker_text=speaker_text.strip(),
                )
                return ok({"model": target_rec["title"], **res})

            return fail(f"未知 action: {action}")
        except Exception as exc:
            return fail(str(exc))

    mcp.tool()(mtools_local_ai)
    register_handler("mtools_local_ai", mtools_local_ai)
