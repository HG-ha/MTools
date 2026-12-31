# -*- coding: utf-8 -*-
"""跨平台物理内存与独立显卡显存探测及模型运行流畅度评估。"""

from __future__ import annotations

from pathlib import Path
import platform
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Optional
import psutil


_GPU_PROBE_CACHE: dict[str, Any] = {"ts": 0.0, "gpus": None}
_GPU_CACHE_LOCK = threading.Lock()


def _probe_discrete_gpus(*, refresh: bool = False) -> list[dict[str, Any]]:
    """跨平台探测独立显卡名称、总显存与空闲显存（支持 NVIDIA nvidia-smi、Linux AMD/Intel sysfs、Windows 64位注册表）。"""
    now_mono = time.monotonic()
    with _GPU_CACHE_LOCK:
        cached_gpus = _GPU_PROBE_CACHE.get("gpus")
        cached_ts = float(_GPU_PROBE_CACHE.get("ts") or 0.0)
    if not refresh and cached_gpus is not None and (now_mono - cached_ts) < 15.0:
        return list(cached_gpus)

    gpus: list[dict[str, Any]] = []
    sys_name = platform.system()

    # 1. NVIDIA (Windows / Linux)：可同时精确拿到总显存与实时空闲显存
    nvsmi = shutil.which("nvidia-smi")
    if nvsmi:
        try:
            res = subprocess.run(
                [nvsmi, "--query-gpu=index,name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0 and res.stdout.strip():
                for line in res.stdout.strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) < 4:
                        continue
                    try:
                        tot_s, free_s = parts[2], parts[3]
                        if not tot_s or tot_s.startswith("[") or tot_s.upper() in ("N/A", "NA"):
                            continue
                        tot_gb = round(float(tot_s) / 1024.0, 1)
                        if tot_gb < 1.0:
                            continue
                        if not free_s or free_s.startswith("[") or free_s.upper() in ("N/A", "NA"):
                            free_gb = round(tot_gb * 0.86, 1)
                        else:
                            free_gb = max(0.0, min(tot_gb, round(float(free_s) / 1024.0, 1)))
                        gpus.append({
                            "index": int(parts[0]) if parts[0].isdigit() else len(gpus),
                            "name": parts[1],
                            "vram_gb": tot_gb,
                            "free_vram_gb": free_gb,
                            "vendor": "nvidia",
                        })
                    except (ValueError, TypeError):
                        continue
        except Exception:
            pass
    if gpus:
        with _GPU_CACHE_LOCK:
            _GPU_PROBE_CACHE["ts"] = now_mono
            _GPU_PROBE_CACHE["gpus"] = list(gpus)
        return gpus

    # 2. Linux AMD Radeon / Instinct / Intel Arc (内核 DRM sysfs，零子进程毫秒级读取)
    if sys_name == "Linux":
        drm_root = Path("/sys/class/drm")
        if drm_root.is_dir():
            for card_dir in sorted(drm_root.glob("card[0-9]*")):
                if "-" in card_dir.name:
                    continue
                tot_f = card_dir / "device" / "mem_info_vram_total"
                used_f = card_dir / "device" / "mem_info_vram_used"
                if not tot_f.is_file():
                    continue
                try:
                    tot_b = int(tot_f.read_text(encoding="utf-8").strip())
                    if tot_b < 1024 * 1024 * 1024:
                        continue
                    used_b = int(used_f.read_text(encoding="utf-8").strip()) if used_f.is_file() else int(tot_b * 0.12)
                    tot_gb = round(tot_b / (1024 ** 3), 1)
                    free_gb = round(max(0.0, (tot_b - used_b) / (1024 ** 3)), 1)
                    prod_f = card_dir / "device" / "product_name"
                    g_name = prod_f.read_text(encoding="utf-8").strip() if prod_f.is_file() else f"独立显卡 ({card_dir.name})"
                    gpus.append({
                        "index": len(gpus),
                        "name": g_name or "Linux 独立显卡",
                        "vram_gb": tot_gb,
                        "free_vram_gb": free_gb,
                        "vendor": "drm",
                    })
                except Exception:
                    pass
        if gpus:
            with _GPU_CACHE_LOCK:
                _GPU_PROBE_CACHE["ts"] = now_mono
                _GPU_PROBE_CACHE["gpus"] = list(gpus)
            return gpus

    # 3. Windows AMD Radeon / Intel Arc / 无 nvidia-smi 环境：读取注册表 64 位 qwMemorySize（规避 WMI 32 位 4GB 截断）
    if sys_name == "Windows":
        try:
            import winreg  # type: ignore[import-not-found]

            cls_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cls_path) as root_key:
                sub_cnt = winreg.QueryInfoKey(root_key)[0]
                for i in range(sub_cnt):
                    sub_name = winreg.EnumKey(root_key, i)
                    if not (len(sub_name) == 4 and sub_name.isdigit()):
                        continue
                    try:
                        with winreg.OpenKey(root_key, sub_name) as sk:
                            desc, _ = winreg.QueryValueEx(sk, "DriverDesc")
                            desc_s = str(desc or "").strip()
                            desc_l = desc_s.lower()
                            if not desc_s or any(
                                bad in desc_l
                                for bad in (
                                    "basic render", "virtual", "remote display",
                                    "indirect display", "parsec", "citrix", "mirror", "spacedesk",
                                )
                            ):
                                continue
                            # 过滤明显的核显/UMA 共享内存键与无有效 PCI 匹配信息的残留键
                            if any(igpu in desc_l for igpu in ("uhd graphics", "hd graphics", "iris(r) plus", "iris(r) xe")) and "arc" not in desc_l:
                                continue
                            try:
                                match_id, _ = winreg.QueryValueEx(sk, "MatchingDeviceId")
                                match_s = str(match_id or "").strip().lower()
                                if match_s and not match_s.startswith("pci\\"):
                                    continue
                            except OSError:
                                pass
                            try:
                                drv_ver, _ = winreg.QueryValueEx(sk, "DriverVersion")
                                if not str(drv_ver or "").strip():
                                    continue
                            except OSError:
                                pass
                            mem_val = 0
                            for v_name in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                                try:
                                    raw_v, _ = winreg.QueryValueEx(sk, v_name)
                                    if isinstance(raw_v, int) and not isinstance(raw_v, bool) and raw_v > 0:
                                        mem_val = raw_v
                                        break
                                    if isinstance(raw_v, (bytes, bytearray)) and len(raw_v) in (4, 8):
                                        mem_val = int.from_bytes(raw_v, "little", signed=False)
                                        if mem_val > 0:
                                            break
                                except OSError:
                                    continue
                            tot_gb = round(mem_val / (1024 ** 3), 1)
                            if (
                                ("radeon(tm) graphics" in desc_l or "radeon graphics" in desc_l)
                                and not any(d in desc_l for d in ("rx ", " pro ", "instinct", "radeon vii"))
                                and tot_gb <= 2.5
                            ):
                                continue
                            if 1.5 <= tot_gb <= 512.0:
                                gpus.append({
                                    "index": len(gpus),
                                    "name": desc_s,
                                    "vram_gb": tot_gb,
                                    "free_vram_gb": round(tot_gb * 0.86, 1),
                                    "vendor": "winreg",
                                })
                    except OSError:
                        continue
        except Exception:
            pass
    with _GPU_CACHE_LOCK:
        _GPU_PROBE_CACHE["ts"] = now_mono
        _GPU_PROBE_CACHE["gpus"] = list(gpus)
    return gpus


def detect_hardware_budget(gpu_device_id: int = 0, *, refresh: bool = False) -> dict[str, Any]:
    """探测本机物理内存与可用 GPU 显存预算（区分 Apple 统一内存、Windows/Linux 独立显卡与纯 CPU）。"""
    vm = psutil.virtual_memory()
    ram_gb = round(vm.total / (1024 ** 3), 1)
    avail_ram_gb = round(vm.available / (1024 ** 3), 1)
    vram_gb = 0.0
    free_vram_gb = 0.0
    gpu_name = ""
    is_unified_memory = False
    sys_name = platform.system()

    if sys_name == "Darwin" and "arm" in (platform.machine() or "").lower():
        is_unified_memory = True
        wired_mb = 0
        try:
            import ctypes

            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            val_32 = ctypes.c_int32(0)
            sz_i = ctypes.c_size_t(ctypes.sizeof(val_32))
            if libc.sysctlbyname(b"iogpu.wired_limit_mb", ctypes.byref(val_32), ctypes.byref(sz_i), None, 0) == 0 and sz_i.value == 4:
                wired_mb = max(0, int(val_32.value))
            else:
                val_64 = ctypes.c_int64(0)
                sz_64 = ctypes.c_size_t(ctypes.sizeof(val_64))
                if libc.sysctlbyname(b"iogpu.wired_limit_mb", ctypes.byref(val_64), ctypes.byref(sz_64), None, 0) == 0 and sz_64.value == 8:
                    wired_mb = max(0, int(val_64.value))
        except Exception:
            wired_mb = 0
        max_wired_mb = int(ram_gb * 1024)
        if wired_mb > max_wired_mb:
            wired_mb = max_wired_mb
        vram_gb = round(wired_mb / 1024.0, 1) if wired_mb >= 2048 else round(ram_gb * 0.70, 1)
        free_vram_gb = round(min(vram_gb, max(0.0, avail_ram_gb)), 1)
        gpu_name = "Apple 芯片统一内存"
        device_summary = f"Apple 芯片 · {ram_gb:.0f} GB 统一内存"
        effective_fast_gb = vram_gb
        max_hybrid_gb = round(max(effective_fast_gb, ram_gb * 0.78), 1)
    else:
        gpus = _probe_discrete_gpus(refresh=refresh)
        chosen: Optional[dict[str, Any]] = None
        if gpus:
            for g in gpus:
                if int(g.get("index", -1)) == int(gpu_device_id):
                    chosen = g
                    break
            if chosen is None:
                chosen = max(gpus, key=lambda g: float(g.get("vram_gb") or 0.0))
        if chosen is not None and float(chosen.get("vram_gb") or 0.0) >= 1.5:
            gpu_name = str(chosen["name"])
            vram_gb = float(chosen["vram_gb"])
            free_vram_gb = float(chosen.get("free_vram_gb", round(vram_gb * 0.86, 1)))
            device_summary = f"{gpu_name} ({vram_gb:.0f} GB 显存) + {ram_gb:.0f} GB 内存"
            # 独立显卡机器：「本机流畅」严格以独立显存能否全载为准（不再因 64GB 大内存+8GB 小显存误标纯显存流畅）
            effective_fast_gb = round(vram_gb * 0.90, 1)
            max_hybrid_gb = round(ram_gb * 0.78 + vram_gb * 0.85, 1)
        else:
            device_summary = f"本机内存 {ram_gb:.0f} GB（未检测到独立显卡，使用 CPU / 核显）"
            effective_fast_gb = round(min(6.5, ram_gb * 0.48), 1)
            max_hybrid_gb = round(ram_gb * 0.78, 1)

    recommend_max_file_gb = round(max(0.8, (effective_fast_gb - 0.35) / 1.18), 1)
    return {
        "ram_gb": ram_gb,
        "avail_ram_gb": avail_ram_gb,
        "vram_gb": vram_gb,
        "free_vram_gb": free_vram_gb,
        "is_unified_memory": is_unified_memory,
        "gpu_name": gpu_name or ("通用显卡 / CPU" if sys_name != "Darwin" else "Mac"),
        "device_summary": device_summary,
        "fast_budget_gb": round(effective_fast_gb, 1),
        "hybrid_budget_gb": round(max_hybrid_gb, 1),
        "recommend_max_file_gb": recommend_max_file_gb,
    }


def evaluate_model_fit_detail(
    size_bytes: int,
    hw: dict[str, Any],
    *,
    capability: str = "chat",
) -> dict[str, Any]:
    """根据常驻权重字节数、目标模态引擎（Llama 分层混合 vs SD 分阶段卸载）及显存/内存架构返回精准评估。"""
    if size_bytes <= 0:
        return {
            "tone": "neutral",
            "label": "体积待获取",
            "runtime_gb": 0.0,
            "reason": "正在读取该模型的真实文件大小…",
        }
    file_gb = size_bytes / (1024 ** 3)
    need_gb = round(file_gb * 1.18 + 0.35, 1)
    ram_gb = float(hw.get("ram_gb", 0) or 0)
    vram_gb = float(hw.get("vram_gb", 0) or 0)
    ram_txt = f"{ram_gb:.0f} GB"
    vram_txt = f"{vram_gb:.0f} GB"
    fast_gb = float(hw.get("fast_budget_gb", 0) or 0)
    max_alloc_gb = round(float(hw.get("hybrid_budget_gb", 0) or ram_gb * 0.78), 1)

    is_unified = bool(
        hw.get("is_unified_memory")
        or "统一内存" in str(hw.get("gpu_name") or "")
        or "统一内存" in str(hw.get("device_summary") or "")
    )
    is_discrete_gpu = bool((not is_unified) and vram_gb >= 1.5)
    is_diffusion = capability in ("image_gen", "video_gen")

    # ── 分支 A：Windows / Linux 独立显卡（显存 + 内存双池异构评估） ──
    if is_discrete_gpu:
        if need_gb <= fast_gb:
            return {
                "tone": "ok",
                "label": "本机流畅",
                "runtime_gb": need_gb,
                "reason": f"预计显存占用约 {need_gb} GB（本机独立显存 {vram_txt}），可全载入显卡高速运行",
            }
        if need_gb <= max_alloc_gb:
            if is_diffusion:
                # stable-diffusion.cpp 开启 --offload-to-cpu + --vae-tiling 后，峰值显存约为单阶段活跃权重的 ~48%
                stage_peak_gb = round(need_gb * 0.48, 1)
                if stage_peak_gb <= vram_gb and need_gb <= max(ram_gb * 0.82, vram_gb):
                    return {
                        "tone": "warn",
                        "label": "显存+内存卸载",
                        "runtime_gb": need_gb,
                        "reason": (
                            f"模型总重约 {need_gb} GB 超出独立显存（{vram_txt}），运行时将自动开启 CPU-GPU 分阶段显存卸载"
                            f"（借用系统内存 {ram_txt}），可正常生成但耗时增加"
                        ),
                    }
                return {
                    "tone": "error",
                    "label": "显存不足",
                    "runtime_gb": need_gb,
                    "reason": (
                        f"模型总重约 {need_gb} GB，即使启用内存分层卸载，单阶段峰值（约 {stage_peak_gb} GB）仍超出"
                        f"独立显存上限（{vram_txt}），建议选择更低比特量化版"
                    ),
                }
            return {
                "tone": "warn",
                "label": "显存+内存混合",
                "runtime_gb": need_gb,
                "reason": (
                    f"预计共需约 {need_gb} GB，超出独立显存（{vram_txt}），Llama 引擎将自动把溢出层拆分至系统内存"
                    f"（总内存 {ram_txt}）混合推理，速度低于纯显存运行"
                ),
            }
        return {
            "tone": "error",
            "label": "带不动（显存/内存不足）",
            "runtime_gb": need_gb,
            "reason": (
                f"预计共需约 {need_gb} GB，超出独立显存（{vram_txt}）与安全可用系统内存之和"
                f"（混合上限约 {max_alloc_gb} GB / 总内存 {ram_txt}），加载易失败"
            ),
        }

    # ── 分支 B：Apple Silicon 统一内存 / 纯 CPU 设备 ──
    if need_gb <= fast_gb:
        return {
            "tone": "ok",
            "label": "本机流畅",
            "runtime_gb": need_gb,
            "reason": f"预计常驻约 {need_gb} GB 内存（本机安全可用上限约 {max_alloc_gb} GB），可流畅运行",
        }
    if need_gb <= max_alloc_gb:
        return {
            "tone": "warn",
            "label": "可跑但偏慢",
            "runtime_gb": need_gb,
            "reason": f"预计常驻约 {need_gb} GB 内存，接近本机安全可用上限（约 {max_alloc_gb} GB / 总内存 {ram_txt}），建议关闭大型软件后使用",
        }
    if ram_gb > 0 and need_gb <= ram_gb:
        return {
            "tone": "error",
            "label": "带不动（内存不足）",
            "runtime_gb": need_gb,
            "reason": f"预计常驻约 {need_gb} GB 内存，超出扣除系统预留后的安全上限（约 {max_alloc_gb} GB / 总内存 {ram_txt}），加载易卡顿或失败",
        }
    return {
        "tone": "error",
        "label": "带不动（内存不足）",
        "runtime_gb": need_gb,
        "reason": f"预计常驻约 {need_gb} GB 内存，超出本机物理总内存（{ram_txt}），加载易卡死或失败",
    }


def evaluate_model_fit(size_bytes: int, hw: dict[str, Any], *, capability: str = "chat") -> tuple[str, str]:
    """兼容简版元组返回 ('ok'|'warn'|'error', 提示文案)。"""
    d = evaluate_model_fit_detail(size_bytes, hw, capability=capability)
    return str(d["tone"]), str(d["label"])
