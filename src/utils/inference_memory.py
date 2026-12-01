"""视频模型在分配大块内存之前检查可用资源。"""

import psutil
import subprocess


def cuda_memory_limit(configured_mb, device_id):
    """CUDA 分配上限取用户设置与当前空闲显存的较小值。"""
    try:
        result = subprocess.run(
            ["nvidia-smi", f"--id={device_id}", "--query-gpu=memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0:
            free = int(result.stdout.strip().splitlines()[0])
            return min(configured_mb, max(1, int(free * .8)))
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        pass
    return configured_mb


class InferenceMemoryGuard:
    def __init__(self):
        self.process = psutil.Process()

    def check(self, required=0):
        memory = psutil.virtual_memory()
        reserve = max(512 * 1024**2, int(memory.total * .1))
        limit = min(8 * 1024**3, int(memory.total * .5))
        if memory.available - required < reserve or self.process.memory_info().rss + required > limit:
            raise MemoryError("可用内存不足，已停止处理。请降低输入视频分辨率或关闭占用内存较大的程序后重试。")
