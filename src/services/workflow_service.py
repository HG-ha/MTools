# -*- coding: utf-8 -*-
"""工具流水线 (Workflow) 编排服务模块。

允许用户将任意 MTools 工具步骤串联保存为可复用预设，进行一键批处理并直接暴露给 MCP。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Optional, TYPE_CHECKING

from utils import get_unique_path

if TYPE_CHECKING:
    from services.config_service import ConfigService


DEFAULT_WORKFLOW_PRESETS: list[dict[str, Any]] = [
    {
        "name": "图片发布优化",
        "description": "去除 EXIF 隐私信息 → 限制最大宽度 1920px → 压缩转 WebP",
        "builtin": True,
        "steps": [
            {"tool_id": "image.exif", "params": {}},
            {"tool_id": "image.resize", "params": {"width": 1920, "keep_aspect": True}},
            {"tool_id": "image.format", "params": {"target_format": "webp", "quality": "high"}},
        ],
    },
    {
        "name": "PDF 归档打包",
        "description": "文档拍照矫正漂白 → 多图合并为单份 PDF",
        "builtin": True,
        "steps": [
            {"tool_id": "image.doc_scan", "params": {"auto_crop": True, "enhance_mode": "shadow_remove"}},
            {"tool_id": "others.pdf_tool", "params": {"pdf_action": "images_to_pdf"}, "batch_merge": True},
        ],
    },
    {
        "name": "口播视频精简",
        "description": "静音段自动切除 → 生成 SRT 字幕",
        "builtin": True,
        "steps": [
            {"tool_id": "video.silence_remove", "params": {"silence_mode": "ffmpeg", "noise_db": -35.0, "min_silence": 0.6}},
            {"tool_id": "video.subtitle", "params": {"language": "zh"}},
        ],
    },
]


class WorkflowService:
    """批处理工具流水线服务。"""

    CONFIG_KEY = "workflow_presets"

    def __init__(self, config_service: 'ConfigService') -> None:
        self.config_service = config_service

    def list_presets(self) -> list[dict[str, Any]]:
        custom = self.config_service.get_config_value(self.CONFIG_KEY, []) or []
        return [*DEFAULT_WORKFLOW_PRESETS, *custom]

    def save_preset(
        self,
        name: str,
        description: str,
        steps: list[dict[str, Any]],
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("预设名称不能为空")
        if not steps:
            raise ValueError("流水线至少需要 1 个步骤")

        custom = list(self.config_service.get_config_value(self.CONFIG_KEY, []) or [])
        custom = [p for p in custom if p.get("name") != clean_name]
        entry = {
            "name": clean_name,
            "description": (description or "").strip(),
            "builtin": False,
            "steps": steps,
        }
        custom.append(entry)
        self.config_service.set_config_value(self.CONFIG_KEY, custom)
        self.config_service.save_config()
        return entry

    def delete_preset(self, name: str) -> bool:
        custom = list(self.config_service.get_config_value(self.CONFIG_KEY, []) or [])
        updated = [p for p in custom if p.get("name") != name]
        if len(updated) == len(custom):
            return False
        self.config_service.set_config_value(self.CONFIG_KEY, updated)
        self.config_service.save_config()
        return True

    def run_workflow(
        self,
        steps: list[dict[str, Any]],
        input_paths: list[Path],
        *,
        output_dir: Optional[Path] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        """按顺序执行多步工具流水线，自动将上一步输出串联为下一步输入。"""
        if not steps:
            raise ValueError("流水线步骤为空")
        if not input_paths:
            raise ValueError("请至少提供 1 个输入文件")

        import mcp_server.app  # noqa: F401 - 确保所有 handler 已注册
        from mcp_server.handlers import call_handler
        from mcp_server.runtime import init_runtime
        from mcp_server.tool_ids import TOOL_ID_MAP

        init_runtime(self.config_service)

        out_root = Path(output_dir) if output_dir else (self.config_service.get_output_dir() / "workflow")
        out_root.mkdir(parents=True, exist_ok=True)

        current_files = [Path(p) for p in input_paths]
        logs: list[dict[str, Any]] = []
        total_steps = len(steps)

        for step_idx, step in enumerate(steps):
            tool_id = str(step.get("tool_id", "")).strip()
            if tool_id not in TOOL_ID_MAP:
                raise ValueError(f"第 {step_idx + 1} 步使用了未知工具 ID: {tool_id}")
            mcp_tool, action = TOOL_ID_MAP[tool_id]
            base_params = dict(step.get("params") or {})
            is_last = step_idx == total_steps - 1
            batch_merge = bool(step.get("batch_merge")) or (
                tool_id in ("image.puzzle.merge", "video.ts_merge")
                or (tool_id == "video.trim_merge" and base_params.get("video_edit_mode") == "merge")
                or (tool_id == "others.pdf_tool" and base_params.get("pdf_action") in ("merge", "images_to_pdf"))
            )

            if progress_callback:
                progress_callback(step_idx / total_steps, f"执行步骤 {step_idx + 1}/{total_steps}: {tool_id}")

            next_files: list[Path] = []
            if batch_merge:
                call_params = dict(base_params)
                call_params["input_paths"] = ",".join(str(p) for p in current_files)
                if is_last and "output_path" not in call_params:
                    first = current_files[0]
                    ext = ".pdf" if tool_id == "others.pdf_tool" else first.suffix
                    call_params["output_path"] = str(
                        get_unique_path(out_root / f"{first.stem}_workflow{ext}", add_sequence=True)
                    )
                resp_str = call_handler(mcp_tool, action=action, **call_params)
                resp = json.loads(resp_str)
                logs.append({"step": step_idx + 1, "tool_id": tool_id, "result": resp})
                if not resp.get("ok"):
                    raise RuntimeError(f"步骤 {step_idx + 1} ({tool_id}) 失败: {resp.get('error')}")
                if resp.get("output_path"):
                    next_files.append(Path(resp["output_path"]))
            else:
                for fpath in current_files:
                    call_params = dict(base_params)
                    call_params["input_path"] = str(fpath)
                    if is_last and "output_path" not in call_params and "target_format" not in call_params:
                        call_params["output_path"] = str(
                            get_unique_path(out_root / f"{fpath.stem}_workflow{fpath.suffix}", add_sequence=True)
                        )
                    resp_str = call_handler(mcp_tool, action=action, **call_params)
                    resp = json.loads(resp_str)
                    logs.append({"step": step_idx + 1, "tool_id": tool_id, "input": str(fpath), "result": resp})
                    if not resp.get("ok"):
                        raise RuntimeError(f"步骤 {step_idx + 1} ({tool_id}) 失败: {resp.get('error')}")
                    if resp.get("output_path"):
                        next_files.append(Path(resp["output_path"]))
                    elif resp.get("output_paths"):
                        next_files.extend(Path(x) for x in resp["output_paths"])
                    else:
                        next_files.append(fpath)

            current_files = next_files or current_files

        if progress_callback:
            progress_callback(1.0, "流水线执行完成")

        return {
            "output_files": [str(p) for p in current_files],
            "steps_executed": total_steps,
            "logs": logs,
        }
