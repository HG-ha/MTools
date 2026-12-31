"""桌面对话的上下文窗口。-1 按需扩容，0 固定原生长度，正数固定用户指定长度。"""
from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Any, NamedTuple

import httpx


AUTO_CONTEXT = -1
UNKNOWN_CONTEXT = 8192


def initial_context(native: int, max_output: int, *, minimum: int = 0) -> int:
    """按需分档，向上取整到 2 的幂，最后一档以 GGUF 原生长度为准。"""
    limit = native or UNKNOWN_CONTEXT
    reserve = max_output if max_output > 0 else 32768
    start = min(65536, max(8192, reserve * 2))
    return min(limit, 1 << (max(start, minimum) - 1).bit_length())


class MemoryEstimate(NamedTuple):
    fixed_mib: int = 0
    cache_mib: int = 0
    device_mib: int = 0
    device_cache_mib: int = 0

    def startup_context(self, requested: int, free_mib: int) -> int:
        """只调整自动模式的冷启动窗口；长请求仍可通过混合推理扩容。"""
        if not self.device_cache_mib or not free_mib or self.device_mib <= free_mib:
            return requested
        # 权重及计算缓冲按不变估算，将显存余量分给随上下文长度增长的 KV。
        available = free_mib - (self.device_mib - self.device_cache_mib) - 2048
        if available <= 0:
            return requested
        fit = max(8192, requested * available // self.device_cache_mib)
        return min(requested, 1 << (fit.bit_length() - 1))


def estimate_memory(
    engine: Path, model: Path, requested: int, *, use_gpu: bool, kv: str, parallel: int,
    flash: bool, ple: str,
) -> MemoryEstimate:
    """同版本 llama-fit-params 的估算值。设备占用包含权重、KV 与计算缓冲，不含视觉投影。"""
    probe = engine.with_name("llama-fit-params" + engine.suffix)
    if not probe.is_file():
        return MemoryEstimate()

    command = [
        str(probe), "-m", str(model), "-c", str(requested), "-np", str(max(1, parallel)),
        "-fa", "on" if flash else "off", "-ctk", kv, "-ctv", kv, "--fit-print", "on",
    ]
    if ple:
        command.extend(["--ple", ple])
    if not use_gpu:
        command.extend(["--device", "none"])
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
            timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return MemoryEstimate()
    if result.returncode:
        return MemoryEstimate()
    fixed = cache = device = device_cache = 0
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) == 4 and all(x.isdigit() for x in fields[1:]):
            weights, context, compute = map(int, fields[1:])
            fixed += weights + compute
            cache += context
            if fields[0].casefold() not in ("host", "cpu"):
                device += weights + context + compute
                device_cache += context
    return MemoryEstimate(fixed, cache, device, device_cache)


def memory_context_limit(
    engine: Path, model: Path, requested: int, *, gpu_id: int, use_gpu: bool, kv: str,
    parallel: int, flash: bool, ple: str, projector: str, estimate: MemoryEstimate | None = None,
) -> int:
    """超长窗口检查系统总预算，0 表示不额外限制。"""
    if requested <= 65536:
        return 0
    from services.gguf_model_service import detect_hardware_budget

    if estimate is None:
        estimate = estimate_memory(engine, model, requested, use_gpu=use_gpu, kv=kv,
                                   parallel=parallel, flash=flash, ple=ple)
    fixed, cache = estimate.fixed_mib, estimate.cache_mib
    if not cache or not fixed:
        return 0
    if projector and Path(projector).is_file():
        fixed += Path(projector).stat().st_size // 1048576
    hw = detect_hardware_budget(gpu_id, refresh=True)
    budget = float(hw.get("avail_ram_gb") or 0) * 0.75
    if use_gpu and not hw.get("is_unified_memory"):
        budget += max(0, float(hw.get("free_vram_gb") or 0) - 2.5)
    remaining = budget * 1024 - fixed
    if remaining >= cache:
        return 0
    if remaining <= 0:
        raise RuntimeError("可用内存不足以扩展上下文，请释放内存或选择更小的模型。")
    safe = int(requested * remaining / cache)
    if safe < 256:
        raise RuntimeError("可用内存不足以分配上下文，请释放内存或降低 KV 缓存精度。")
    return 1 << (safe.bit_length() - 1)


def history_for_chat(messages: list[dict], capacity: int, *, start: int = 0) -> list[dict]:
    """按完整问答组从后往前取候选。只做低成本粗筛，模板及附件的 token 数由后端计算。"""
    history = []
    used = 0
    media_turns = 0
    # 当前输入始终保留。历史媒体限制重编码数量，防止在精确计数前就解码数百个视频。
    for idx in range(len(messages) - 1, start - 1, -1):
        msg = messages[idx]
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        if role == "assistant" and not str(msg.get("content") or "").strip():
            continue
        media = any(msg.get(k) for k in ("images", "videos", "audios", "docs"))
        if media:
            media_turns += 1
        if history and used >= capacity:
            break
        # 旧附件不重复编码，但继续保留其文字问答。历史思考、工具执行日志不计入新一轮。
        if media_turns > 6 and media:
            msg = {k: v for k, v in msg.items() if k not in ("images", "videos", "audios", "docs")}
        history.append({k: v for k, v in msg.items() if k not in ("thinking", "agent_report", "svg_code")})
        used += 3 + len(msg.get("content") or "") // 6
    while history and history[-1].get("role") != "user":
        history.pop()
    history.reverse()
    return history


class ContextExpansion(Exception):
    """只在推理开始前抛出；不重放已经执行过的推理或工具调用。"""

    def __init__(self, minimum: int):
        self.minimum = minimum
        super().__init__(f"本轮需要至少 {minimum} 个 token")


def _count(client, base: str, payload: dict[str, Any]) -> int:
    try:
        resp = client.post(f"{base}/chat/completions/input_tokens", json=payload, timeout=5.0)
        if resp.status_code == 200:
            return max(0, int(resp.json()["input_tokens"]))
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        pass
    # 老引擎没有计数接口时按 UTF-8 粗估，图片/语音的 base64 长度不是文本 token 数。
    cost = 0
    for msg in payload["messages"]:
        cost += 8
        content = msg.get("content") or ""
        if isinstance(content, list):
            for part in content:
                cost += len(str(part.get("text", "")).encode("utf8")) if part.get("type") == "text" else 1024
        else:
            cost += len(str(content).encode("utf8"))
    return cost


def fit_chat_history(client, base: str, payload: dict[str, Any], ctx: int, *, ceiling: int = 0,
                     desktop_context=None, original: list[dict] | None = None) -> int:
    """精确计数后优先扩容，达到上限才丢弃较早的完整对话，保留系统消息和本次工具链。"""
    requested = payload["max_tokens"]
    limit = max(ceiling, ctx)
    # 输出不限时，不能仅因预留量就把较小的冷启动窗口立即扩回去。
    reserve = min(requested, limit // 2) if requested > 0 else min(32768, ctx // 2)
    protected = 0
    if desktop_context is not None and original:
        tokens, protected = desktop_context.prepare(client, base, payload, original, ctx, reserve, ceiling)
    else:
        tokens = _count(client, base, payload)
    messages = payload["messages"]
    if ctx < ceiling and tokens + reserve > ctx:
        raise ContextExpansion(min(ceiling, tokens + reserve))

    if tokens + reserve > ctx:
        # 最后一轮用户问题、后续 tool_calls 及对应结果不可拆开；Agent 修正提示也属于本轮。
        turns = []
        for idx, item in enumerate(messages):
            if desktop_context is not None and desktop_context.current_turn and idx > desktop_context.current_turn:
                break
            if item.get("role") == "tool" or item.get("tool_calls"):
                break
            if idx >= protected and item.get("role") == "user":
                turns.append(idx)
        if len(turns) > 1:
            prefix = messages[:turns[0]]
            low, high = 1, len(turns) - 1
            # 找到能放入窗口的最长后缀，最多进行对数次 token 计数。
            best = None
            while low <= high:
                mid = (low + high) // 2
                candidate = prefix + messages[turns[mid]:]
                size = _count(client, base, {**payload, "messages": candidate})
                if size + reserve <= ctx or mid == len(turns) - 1:
                    best = candidate, size
                    high = mid - 1
                else:
                    low = mid + 1
            if best:
                payload["messages"], tokens = best
    omitted = False
    if tokens >= ctx and protected >= 2 and desktop_context is not None:
        # 单轮输入本身已接近上限时优先保住当前任务。下一轮仍可使用持久化的摘要。
        payload["messages"] = payload["messages"][:protected - 2] + payload["messages"][protected:]
        tokens = _count(client, base, payload)
        omitted = True
    if tokens >= ctx:
        raise ValueError(f"当前问题和必要输入已占满 {ctx:,} 个上下文 token。请减少附件或调大上下文。")
    if desktop_context is not None:
        desktop_context.session["context_usage"] = {
            "input": tokens, "capacity": ctx, "reserved": reserve, "summary_omitted": omitted,
            "trimmed": len(messages) - len(payload["messages"]) - (2 if omitted else 0),
            "warning": desktop_context.warning,
        }
    return ctx - tokens
