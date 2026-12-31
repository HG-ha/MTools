# -*- coding: utf-8 -*-
"""stable-diffusion.cpp 本地图像生成与多模态视频生成运行时 Mixin。"""

from __future__ import annotations

from collections import deque
from pathlib import Path
import queue
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
import wave
from typing import Any, Callable, Optional, Sequence
from PIL import Image, ImageOps
from ._compat import subprocess, extract_reference_video_audio_wav
from .media_preprocess import (
    EngineNotInstalledError,
    probe_video_duration_seconds,
    _resolve_diffusion_spatial_grid,
    resolve_adaptive_media_dimensions,
    prepare_reference_image_for_sd,
    prepare_reference_video_for_sd,
    probe_audio_duration_seconds,
    prepare_reference_audio,
)
from .web_and_runtime_utils import (
    _build_lib_env,
    _terminate_proc_tree,
    _enrich_record_gguf_meta,
    resolve_video_timing,
    _extract_sd_root_error,
)


_IMAGE_OUTPUT_FORMATS = ("png", "jpg", "webp")
_VIDEO_OUTPUT_FORMATS = ("mp4", "mov", "mkv", "webm", "gif", "webp")
_HYPER_DISTILLED_RE = re.compile(r"(?:^|[-_ /])hyper(?:[-_ /]|$)")
_WAN_MODEL_RE = re.compile(r"(?:^|[-_ /])wan(?:[-_ /.]|\d|$)")


def _run_ffmpeg_cancelable(
    cmd: list[str],
    *,
    cancel_event: Optional[threading.Event] = None,
    timeout: Optional[float] = 0.0,
    err_label: str = "FFmpeg",
) -> tuple[int, str]:
    """使用 Popen + 后台排空 stderr 线程执行 FFmpeg，支持取消与可选超时（<=0 为不限时）并防止管道死锁。"""
    if cancel_event and cancel_event.is_set():
        raise InterruptedError(f"已取消{err_label}")
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.PIPE,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }
    if sys.platform != "win32":
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kwargs)
    err_tail: deque[str] = deque(maxlen=60)

    def _drain_err() -> None:
        stream = proc.stderr
        try:
            if stream is not None:
                for raw in iter(stream.readline, b""):
                    txt = raw.decode("utf-8", errors="replace").strip()
                    if txt:
                        err_tail.append(txt)
        except Exception:
            pass
        finally:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    reader_t = threading.Thread(target=_drain_err, daemon=True, name="sd-ffmpeg-stderr")
    reader_t.start()
    deadline = (time.monotonic() + float(timeout)) if (timeout is not None and float(timeout) > 0) else None
    try:
        while proc.poll() is None:
            if cancel_event and cancel_event.is_set():
                _terminate_proc_tree(proc)
                raise InterruptedError(f"已取消{err_label}")
            if deadline is not None and time.monotonic() >= deadline:
                _terminate_proc_tree(proc)
                raise TimeoutError(f"{err_label}超时（超过 {int(timeout)} 秒）")
            time.sleep(0.1)
        rc = int(proc.returncode or 0)
    finally:
        if proc.poll() is None:
            _terminate_proc_tree(proc)
        reader_t.join(timeout=1.5)
    return rc, "\n".join(err_tail)


def _run_popen_with_line_reader(
    cmd: list[str],
    popen_kwargs: dict[str, Any],
    *,
    cancel_event: Optional[threading.Event],
    on_line: Callable[[str], None],
    cancel_msg: str,
    timeout: Optional[float],
    on_proc_set: Callable[[Optional[subprocess.Popen]], None],
) -> int:
    """非阻塞读取子进程 stdout，定期轮询 cancel_event 与可选超时（<=0 为不限时），并在 reader 线程 finally 中安全关管道。"""
    if cancel_event and cancel_event.is_set():
        raise InterruptedError(cancel_msg)
    proc = subprocess.Popen(cmd, **popen_kwargs)
    on_proc_set(proc)
    chunk_q: queue.Queue[Optional[bytes]] = queue.Queue()

    def _drain_stdout() -> None:
        stream = proc.stdout
        try:
            if stream is not None:
                while True:
                    data = stream.read(256)
                    if not data:
                        break
                    chunk_q.put(data)
        except Exception:
            pass
        finally:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
            chunk_q.put(None)

    reader_t: Optional[threading.Thread] = None
    if proc.stdout is not None:
        reader_t = threading.Thread(target=_drain_stdout, daemon=True, name="sd-cli-stdout")
        reader_t.start()
    eof_seen = proc.stdout is None
    buf = ""
    deadline = (time.monotonic() + float(timeout)) if (timeout is not None and float(timeout) > 0) else None
    try:
        while not eof_seen or proc.poll() is None:
            if cancel_event and cancel_event.is_set():
                _terminate_proc_tree(proc)
                raise InterruptedError(cancel_msg)
            if deadline is not None and time.monotonic() >= deadline:
                _terminate_proc_tree(proc)
                raise TimeoutError(f"推理执行超时（超过 {int(timeout)} 秒），已自动终止")
            if eof_seen:
                time.sleep(0.05)
                continue
            try:
                chunk = chunk_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if chunk is None:
                if buf.strip():
                    on_line(buf)
                    buf = ""
                eof_seen = True
                continue
            buf += chunk.decode("utf-8", errors="replace")
            if "\n" in buf or "\r" in buf:
                parts = re.split(r"[\r\n]+", buf)
                buf = parts[-1]
                for seg in parts[:-1]:
                    on_line(seg)
        rc = proc.wait(timeout=10.0)
        if cancel_event and cancel_event.is_set():
            raise InterruptedError(cancel_msg)
        return int(rc or 0)
    finally:
        on_proc_set(None)
        if proc.poll() is None:
            _terminate_proc_tree(proc)
        if reader_t is not None and reader_t.is_alive():
            reader_t.join(timeout=1.5)


def _write_silent_wav(dst_path: Path, duration_s: float = 1.0, sample_rate: int = 32000, channels: int = 2) -> Path:
    n_frames = max(1, int(round(max(0.1, float(duration_s or 1.0)) * sample_rate)))
    with wave.open(str(dst_path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00" * (n_frames * channels * 2))
    return dst_path


class DiffusionRuntimeMixin:
    """stable-diffusion.cpp 本地 GGUF 文生图、图生图、多参考编辑与视频生成。"""

    @staticmethod
    def _normalize_image_format(raw: str) -> str:
        fmt = str(raw or "png").strip().lower().lstrip(".")
        if fmt == "jpeg":
            return "jpg"
        return fmt if fmt in _IMAGE_OUTPUT_FORMATS else "png"

    @staticmethod
    def _normalize_video_format(raw: str) -> str:
        fmt = str(raw or "").strip().lower().lstrip(".")
        if not fmt:
            return "mp4"
        if fmt not in _VIDEO_OUTPUT_FORMATS:
            raise ValueError(f"不支持的视频输出格式: {fmt}（支持: {', '.join(_VIDEO_OUTPUT_FORMATS)}）")
        return fmt

    @staticmethod
    def _is_h3_native_tiled_video_vae(
        model_record: dict[str, Any],
        meta: Optional[dict[str, Any]] = None,
        model_path: Optional[Path] = None,
        *,
        vae_path: str = "",
    ) -> bool:
        """MiniMax-H3 原版 ViT 视频 VAE 默认内置 256×256（16×16 latent）分块与对应 RoPE 归一化；
        强行覆盖 --vae-tile-size 512x512 会导致网格/小方块接缝伪影。仅对 Sol-H3-VAE 例外。"""
        vae_low = str(vae_path or model_record.get("vae_path") or "").lower()
        if "minimax_h3_sol_vae" in vae_low:
            return False
        m = meta if meta is not None else _enrich_record_gguf_meta(model_record)
        name_part = model_path.name if model_path is not None else str(model_record.get("model_path") or "")
        low_vid_name = f"{model_record.get('id', '')} {model_record.get('repo_id', '')} {name_part}".lower()
        if any(k in low_vid_name for k in ("h3-image", "h3_image")):
            return False
        return (
            str(m.get("architecture") or "").lower() == "ltx2"
            or m.get("tensor_family") == "minimax_h3_av"
            or any(k in low_vid_name for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3"))
        )

    @staticmethod
    def _convert_image_output_format(src_path: Path, fmt: str) -> Path:
        target_fmt = DiffusionRuntimeMixin._normalize_image_format(fmt)
        if target_fmt == "png":
            return src_path
        dst_path = src_path.with_suffix(f".{target_fmt}")
        try:
            with Image.open(src_path) as im:
                if target_fmt == "jpg":
                    if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
                        bg = Image.new("RGB", im.size, (255, 255, 255))
                        rgba = im.convert("RGBA")
                        bg.paste(rgba, mask=rgba.split()[3])
                        save_im = bg
                    else:
                        save_im = im.convert("RGB")
                    save_im.save(dst_path, format="JPEG", quality=95, optimize=True)
                else:
                    save_im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "PA", "P") else im.convert("RGB")
                    save_im.save(dst_path, format="WEBP", quality=95)
            if dst_path.is_file() and dst_path.stat().st_size > 0:
                src_path.unlink(missing_ok=True)
                return dst_path
            dst_path.unlink(missing_ok=True)
            raise RuntimeError(f"图片格式转换失败: {target_fmt.upper()}")
        except Exception:
            dst_path.unlink(missing_ok=True)
            raise

    def _convert_video_output_format(
        self,
        src_path: Path,
        fmt: str,
        ffmpeg_bin: Optional[Path],
        *,
        fps: int = 16,
        cancel_event: Optional[threading.Event] = None,
        timeout: Optional[float] = None,
    ) -> Path:
        target_fmt = self._normalize_video_format(fmt)
        if src_path.suffix.lower().lstrip(".") == target_fmt:
            return src_path
        if ffmpeg_bin is None or not ffmpeg_bin.is_file():
            raise EngineNotInstalledError(
                "ffmpeg",
                f"导出 {target_fmt.upper()} 视频格式需要本地 FFmpeg 组件支持，请在「扩展管理」中安装 FFmpeg",
            )
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("已取消视频格式转换")
        eff_timeout = self.get_inference_timeout_s() if timeout is None else float(timeout)
        dst_path = src_path.with_suffix(f".{target_fmt}")
        try:
            if target_fmt in ("mov", "mkv"):
                copy_cmd = [str(ffmpeg_bin), "-y", "-i", str(src_path), "-c", "copy"]
                if target_fmt == "mov":
                    copy_cmd.extend(["-movflags", "+faststart"])
                copy_cmd.append(str(dst_path))
                rc, _ = _run_ffmpeg_cancelable(
                    copy_cmd, cancel_event=cancel_event, timeout=eff_timeout, err_label=f"视频转封装 {target_fmt.upper()}"
                )
                if rc != 0 or not dst_path.is_file() or dst_path.stat().st_size == 0:
                    dst_path.unlink(missing_ok=True)
                    fb_cmd = [
                        str(ffmpeg_bin), "-y", "-i", str(src_path),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
                        "-c:a", "aac", "-b:a", "192k",
                    ]
                    if target_fmt == "mov":
                        fb_cmd.extend(["-movflags", "+faststart"])
                    fb_cmd.append(str(dst_path))
                    rc_fb, err_fb = _run_ffmpeg_cancelable(
                        fb_cmd, cancel_event=cancel_event, timeout=eff_timeout, err_label=f"视频转码 {target_fmt.upper()}"
                    )
                    if rc_fb != 0:
                        raise RuntimeError(f"视频转封装 {target_fmt.upper()} 失败: {err_fb[-300:]}")
            elif target_fmt == "webm":
                cmd = [
                    str(ffmpeg_bin), "-y", "-i", str(src_path),
                    "-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-pix_fmt", "yuv420p",
                    "-c:a", "libopus", "-b:a", "128k",
                    str(dst_path),
                ]
                rc, err = _run_ffmpeg_cancelable(
                    cmd, cancel_event=cancel_event, timeout=eff_timeout, err_label="视频转码 WebM"
                )
                if rc != 0:
                    raise RuntimeError(f"视频转码 WebM 失败: {err[-300:]}")
            elif target_fmt == "gif":
                eff_gif_fps = max(5, min(24, int(fps or 16)))
                vf = (
                    f"fps={eff_gif_fps},scale=iw:-1:flags=lanczos,"
                    "split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
                )
                cmd = [
                    str(ffmpeg_bin), "-y", "-i", str(src_path),
                    "-vf", vf, "-loop", "0",
                    str(dst_path),
                ]
                rc, err = _run_ffmpeg_cancelable(
                    cmd, cancel_event=cancel_event, timeout=eff_timeout, err_label="视频转码 GIF"
                )
                if rc != 0:
                    raise RuntimeError(f"视频转码 GIF 失败: {err[-300:]}")
            elif target_fmt == "webp":
                eff_wp_fps = max(5, min(24, int(fps or 16)))
                cmd = [
                    str(ffmpeg_bin), "-y", "-i", str(src_path),
                    "-vcodec", "libwebp", "-filter:v", f"fps={eff_wp_fps}",
                    "-lossless", "0", "-q:v", "85", "-loop", "0", "-an",
                    str(dst_path),
                ]
                rc, err = _run_ffmpeg_cancelable(
                    cmd, cancel_event=cancel_event, timeout=eff_timeout, err_label="视频转码 WebP"
                )
                if rc != 0 or not dst_path.is_file() or dst_path.stat().st_size == 0:
                    dst_path.unlink(missing_ok=True)
                    # 部分精简 FFmpeg 构建未内置 libwebp 编码器，回退至 cv2 + Pillow 合成动态 WebP（带帧数/像素上限与浮点步长）
                    try:
                        import cv2

                        cap = cv2.VideoCapture(str(src_path))
                        frames_pil: list[Image.Image] = []
                        max_frames = 300
                        max_pixels = 1280 * 720
                        try:
                            src_fps = float(cap.get(cv2.CAP_PROP_FPS) or eff_wp_fps)
                            if src_fps <= 0.5 or src_fps > 240.0:
                                src_fps = float(eff_wp_fps)
                            step = max(1.0, src_fps / float(eff_wp_fps))
                            next_pick = 0.0
                            idx_f = 0
                            while len(frames_pil) < max_frames:
                                if cancel_event and cancel_event.is_set():
                                    raise InterruptedError("已取消 WebP 转换")
                                ok_f, bgr = cap.read()
                                if not ok_f or bgr is None:
                                    break
                                if idx_f + 1e-6 >= next_pick:
                                    pil_im = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
                                    pw, ph = pil_im.size
                                    if pw * ph > max_pixels:
                                        sc = (max_pixels / float(pw * ph)) ** 0.5
                                        pil_im = pil_im.resize(
                                            (max(2, int(round(pw * sc))), max(2, int(round(ph * sc)))),
                                            Image.Resampling.LANCZOS,
                                        )
                                    frames_pil.append(pil_im)
                                    next_pick += step
                                idx_f += 1
                        finally:
                            cap.release()
                        if not frames_pil:
                            raise RuntimeError("未能读取视频帧")
                        if cancel_event and cancel_event.is_set():
                            raise InterruptedError("已取消 WebP 转换")
                        dur_ms = max(20, int(round(1000.0 / float(eff_wp_fps))))
                        frames_pil[0].save(
                            dst_path,
                            format="WEBP",
                            save_all=True,
                            append_images=frames_pil[1:],
                            duration=dur_ms,
                            loop=0,
                            quality=85,
                        )
                    except InterruptedError:
                        raise
                    except Exception as wp_exc:
                        raise RuntimeError(f"视频转码 WebP 失败: {wp_exc} | {err[-200:]}") from wp_exc

            if dst_path.is_file() and dst_path.stat().st_size > 0:
                src_path.unlink(missing_ok=True)
                return dst_path
            raise RuntimeError(f"视频格式转换失败: {target_fmt.upper()}")
        except Exception:
            dst_path.unlink(missing_ok=True)
            raise

    def _resolve_sd_multi_gpu_backend_tag(self, comp: dict[str, Any]) -> str:
        """非 macOS 多卡时仅在后端明确匹配 cuda/vulkan/rocm 时拼接设备索引，避免误传 vulkanN。"""
        dev_id = int(comp.get("gpu_device_id") or 0)
        if dev_id <= 0 or sys.platform == "darwin":
            return ""
        bk = str(comp.get("sd_backend") or "").strip().lower()
        if bk in ("", "auto"):
            try:
                from services.extension_store import get_extension_store

                info = get_extension_store(self.config_service).inspect("sd_cpp")
                bk = str(getattr(info, "backend", "") or "").strip().lower()
            except Exception:
                bk = ""
        if bk in ("cuda", "vulkan", "rocm"):
            return f"{bk}{dev_id}"
        from utils.logger import logger

        logger.warning(f"sd_cpp 后端 '{bk or 'unknown'}' 无法可靠映射多卡设备索引 {dev_id}，已跳过显式 --backend 参数")
        return ""

    def generate_image(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        negative_prompt: str = "",
        width: int = 768,
        height: int = 768,
        steps: int = 8,
        cfg_scale: Optional[float] = None,
        seed: int = -1,
        sampling_method: str = "",
        init_image: Optional[Path] = None,
        ref_images: Optional[Sequence[Path | str]] = None,
        strength: float = 0.72,
        output_format: str = "png",
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._active_sd_ops = int(getattr(self, "_active_sd_ops", 0)) + 1
        try:
            return self._generate_image_impl(
                model_record,
                prompt,
                negative_prompt=negative_prompt,
                width=width,
                height=height,
                steps=steps,
                cfg_scale=cfg_scale,
                seed=seed,
                sampling_method=sampling_method,
                init_image=init_image,
                ref_images=ref_images,
                strength=strength,
                output_format=output_format,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
        finally:
            with self._lock:
                self._active_sd_ops = max(0, int(getattr(self, "_active_sd_ops", 0)) - 1)

    def _generate_image_impl(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        negative_prompt: str = "",
        width: int = 768,
        height: int = 768,
        steps: int = 8,
        cfg_scale: Optional[float] = None,
        seed: int = -1,
        sampling_method: str = "",
        init_image: Optional[Path] = None,
        ref_images: Optional[Sequence[Path | str]] = None,
        strength: float = 0.72,
        output_format: str = "png",
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        from services.gguf_model_service import GgufModelService, resolve_model_reference_policy

        sd_bin = self._resolve_engine_binary("sd_cpp")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"生图模型文件不存在: {model_path}")

        raw_imgs: list[Path] = []
        if init_image and Path(init_image).is_file():
            raw_imgs.append(Path(init_image))
        for rp in (ref_images or []):
            if rp and Path(rp).is_file() and Path(rp) not in raw_imgs:
                raw_imgs.append(Path(rp))

        img_grid, img_min_px, _ = _resolve_diffusion_spatial_grid(model_record, "image_gen")
        exact_restore_wh: Optional[tuple[int, int]] = None
        if int(width or 0) <= 0 or int(height or 0) <= 0:
            width, height, exact_restore_wh = resolve_adaptive_media_dimensions(
                capability="image_gen",
                model_record=model_record,
                prompt=prompt,
                init_image=init_image,
                ref_images=raw_imgs,
            )
        else:
            width = max(img_min_px, min(2560, int(round(int(width) / float(img_grid))) * img_grid))
            height = max(img_min_px, min(2560, int(round(int(height) / float(img_grid))) * img_grid))
        steps = max(1, min(150, int(steps)))
        strength = max(0.05, min(1.0, float(strength)))

        out_fmt = self._normalize_image_format(output_format)
        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        actual_seed = seed if seed >= 0 else random.randint(1, 2_147_483_647)
        out_path = out_dir / f"gen_{int(time.time())}_{actual_seed}_{uuid.uuid4().hex[:6]}.png"

        has_any_ref = bool(raw_imgs)
        try:
            model_record = GgufModelService.instance(self.config_service).ensure_diffusion_companions(
                model_record,
                need_vision=has_any_ref,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
        except InterruptedError:
            raise
        except Exception as comp_exc:
            raise RuntimeError(str(comp_exc)) from comp_exc

        meta = _enrich_record_gguf_meta(model_record)
        ref_policy = resolve_model_reference_policy(model_record)
        max_ref_imgs = int(ref_policy.get("max_images") or 0)
        img_role = str(ref_policy.get("image_role") or "none")
        if raw_imgs and max_ref_imgs <= 0:
            raise ValueError(f"当前模型（{model_record.get('title') or model_path.stem}）为纯文生图架构，不支持传入参考图或底图。")
        if raw_imgs and len(raw_imgs) > max_ref_imgs:
            if max_ref_imgs == 1:
                raise ValueError(
                    f"当前模型（{model_record.get('title') or model_path.stem}）最多仅支持 1 张参考底图重绘（不支持多参考图联合注入），请仅保留 1 张参考图。"
                )
            raise ValueError(
                f"当前模型最多支持 {max_ref_imgs} 张参考图片（当前传入了 {len(raw_imgs)} 张），请精简参考图数量后再试。"
            )

        arch = str(meta.get("architecture") or "").lower()
        layout = str(meta.get("diffusion_layout") or "")
        t_family = str(meta.get("tensor_family") or "").lower()
        low_name = f"{model_record.get('id', '')} {model_path.name}".lower()
        is_h3_image = (
            t_family == "minimax_h3_image"
            or any(k in low_name for k in ("minimax-h3-image", "minimax_h3_image", "h3-image", "h3_image", "p-h3-image", "p_h3_image"))
        )
        is_qwen_image_v21 = t_family == "qwen_image" and (
            bool(meta.get("qwen_image_v21")) or bool(re.search(r"qwen[-_ ]?image[-_ ]?2[._-]?1", low_name))
        )
        is_qwen_image_v21_turbo = is_qwen_image_v21 and "turbo" in low_name
        vae_path = str(model_record.get("vae_path") or "").strip()
        te_path = str(model_record.get("te_path") or "").strip()
        te_kind = str(model_record.get("te_kind") or "llm").strip()
        llm_vis_path = str(model_record.get("llm_vision_path") or "").strip()
        connectors_path = str(model_record.get("embeddings_connectors_path") or "").strip()
        clip_l_path = str(model_record.get("clip_l_path") or "").strip()
        clip_g_path = str(model_record.get("clip_g_path") or "").strip()
        clip_vis_path = str(model_record.get("clip_vision_path") or "").strip()
        has_split_aux = any(
            p and Path(p).is_file()
            for p in (vae_path, te_path, llm_vis_path, connectors_path, clip_l_path, clip_g_path)
        )
        if has_split_aux or layout == "standalone_dit" or is_h3_image:
            self.unload_model(force=False)

        if layout == "bundled" and not has_split_aux:
            model_flag = "-m"
        elif (
            has_split_aux
            or layout == "standalone_dit"
            or is_h3_image
            or any(k in low_name for k in ("flux", "z-image", "z_image", "sd3", "chroma", "qwen", "lumina", "pixart", "auraflow"))
        ):
            model_flag = "--diffusion-model"
        else:
            model_flag = "-m"

        is_distilled_name = any(
            k in low_name
            for k in ("sd_turbo", "sd-turbo", "sdxl-turbo", "sdxl_turbo", "z-image-turbo", "z_image_turbo", "-turbo", "_turbo", "schnell", "lcm", "lightning")
        ) or bool(_HYPER_DISTILLED_RE.search(low_name))
        if cfg_scale is None or float(cfg_scale) <= 0:
            if meta.get("has_guidance_embed") or arch in ("flux", "flux2", "chroma") or is_distilled_name or is_h3_image:
                eff_cfg = 1.0
            elif is_qwen_image_v21:
                # Qwen-Image 2.1 官方推荐 CFG 6.0（Turbo 已在上方按蒸馏模型取 1.0）
                eff_cfg = 6.0
            elif (
                arch in ("sd3", "qwen_image", "z_image", "lumina2", "auraflow")
                or t_family in ("z_image", "qwen_image")
                or any(k in low_name for k in ("z-image", "z_image"))
            ):
                eff_cfg = 4.0
            else:
                eff_cfg = 7.0
        else:
            eff_cfg = float(cfg_scale)
        if ("sd_turbo" in low_name or "sd-turbo" in low_name) and int(steps) == 8:
            eff_steps = 4
        elif is_h3_image and int(steps) == 8:
            # MiniMax-H3-Image 内置 6-step PDD 蒸馏采样头，默认 8 步快速档自动对齐至原生 6 步
            eff_steps = 6
        else:
            eff_steps = int(steps)

        comp = self.resolve_compute_policy(str(model_record.get("id") or ""))
        auto_offload_flags, can_discrete_offload = self._resolve_sd_vram_offload_plan(
            model_record, comp, width=int(width), height=int(height), video_frames=1
        )
        ref_tmp_dir = Path(tempfile.mkdtemp(prefix="mtools_sdimg_ref_"))
        try:
            letterbox_tracker: dict[str, tuple[int, int, int, int]] = {}
            norm_imgs: list[Path] = []

            def _prepare_all_ref_imgs(cur_w: int, cur_h: int) -> None:
                norm_imgs.clear()
                letterbox_tracker.clear()
                if not raw_imgs:
                    return
                per_img_max_side = (
                    min(1024, int(ref_policy.get("max_image_side") or 1536))
                    if len(raw_imgs) >= 3
                    else int(ref_policy.get("max_image_side") or 1536)
                )
                need_letterbox = bool(
                    exact_restore_wh is not None
                    and abs(
                        (exact_restore_wh[0] / float(max(1, exact_restore_wh[1])))
                        - (cur_w / float(max(1, cur_h)))
                    )
                    / max(exact_restore_wh[0] / float(max(1, exact_restore_wh[1])), cur_w / float(max(1, cur_h)), 1e-6)
                    > 0.06
                )
                for r_idx, rp in enumerate(raw_imgs):
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消生图任务")
                    norm_imgs.append(
                        prepare_reference_image_for_sd(
                            rp,
                            ref_tmp_dir,
                            role=img_role,
                            target_w=cur_w,
                            target_h=cur_h,
                            max_side=per_img_max_side,
                            idx=r_idx,
                            preserve_full_frame=(exact_restore_wh is not None and (img_role == "init_img" or need_letterbox and r_idx == 0)),
                            crop_box_out=letterbox_tracker if r_idx == 0 else None,
                        )
                    )

            _prepare_all_ref_imgs(int(width), int(height))

            def _build_cmd(flag: str, *, force_offload: bool = False) -> list[str]:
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
                if not comp["sd_use_gpu"]:
                    c.extend(["--backend", "cpu"])
                elif int(comp["gpu_device_id"]) > 0 and sys.platform != "darwin":
                    dev_tag = self._resolve_sd_multi_gpu_backend_tag(comp)
                    if dev_tag:
                        c.extend(["--backend", dev_tag])
                if int(comp["effective_threads"]) > 0:
                    c.extend(["-t", str(int(comp["effective_threads"]))])
                off_flags = (
                    ["--offload-to-cpu", "--vae-tiling", "--vae-tile-size", "512x512", "--vae-tile-overlap", "0.25"]
                    if force_offload
                    else auto_offload_flags
                )
                if off_flags:
                    c.extend(off_flags)
                if sampling_method.strip():
                    c.extend(["--sampling-method", sampling_method.strip()])
                elif "lcm" in low_name:
                    c.extend(["--sampling-method", "lcm"])
                elif "sd_turbo" in low_name or "sd-turbo" in low_name:
                    c.extend(["--sampling-method", "euler_a"])
                if is_h3_image and eff_steps == 6 and not any(k in low_name for k in ("p-h3-image", "p_h3_image")):
                    c.extend(["--sigmas", "minimax-h3-image"])
                if is_qwen_image_v21_turbo:
                    # Qwen-Image 2.1 Turbo 使用固定 8 步 sigma 计划（由 sigma 个数决定实际步数）
                    c.extend(["--sigmas", "qwen-image-2.1-turbo"])
                if flag == "--diffusion-model":
                    if vae_path and Path(vae_path).is_file():
                        c.extend(["--vae", vae_path])
                    if te_path and Path(te_path).is_file():
                        c.extend([f"--{te_kind or 'llm'}", te_path])
                    if llm_vis_path and Path(llm_vis_path).is_file():
                        c.extend(["--llm_vision", llm_vis_path])
                    if (
                        connectors_path
                        and Path(connectors_path).is_file()
                        and "32b" not in Path(te_path).name.lower()
                    ):
                        c.extend(["--embeddings-connectors", connectors_path])
                    if clip_l_path and Path(clip_l_path).is_file():
                        c.extend(["--clip_l", clip_l_path])
                    if clip_g_path and Path(clip_g_path).is_file():
                        c.extend(["--clip_g", clip_g_path])
                    if clip_vis_path and Path(clip_vis_path).is_file():
                        c.extend(["--clip_vision", clip_vis_path])
                if negative_prompt.strip():
                    c.extend(["-n", negative_prompt.strip()])
                if norm_imgs:
                    if img_role == "ref_images":
                        for np_img in norm_imgs:
                            c.extend(["-r", str(np_img)])
                    else:
                        c.extend(["-i", str(norm_imgs[0]), "--strength", f"{strength:.2f}"])
                return c

            t0 = time.perf_counter()
            step_re = re.compile(r"\b(\d+)\s*/\s*(\d+)\b")
            if has_split_aux or layout == "standalone_dit":
                flag_candidates = ["--diffusion-model"]
            elif layout == "bundled":
                flag_candidates = ["-m"]
            else:
                flag_candidates = list(dict.fromkeys([model_flag, "-m", "--diffusion-model"]))

            attempts: list[tuple[str, bool]] = [(f, False) for f in flag_candidates]
            idx_a = 0
            oom_retried = bool(auto_offload_flags) or (not can_discrete_offload)
            res_fallback_retried = False
            while idx_a < len(attempts):
                m_flag, force_off = attempts[idx_a]
                idx_a += 1
                if cancel_event and cancel_event.is_set():
                    out_path.unlink(missing_ok=True)
                    raise InterruptedError("已取消生图任务")
                out_path.unlink(missing_ok=True)
                cmd = _build_cmd(m_flag, force_offload=force_off)
                popen_kwargs: dict[str, Any] = {
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "env": _build_lib_env(sd_bin),
                    "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
                }
                if sys.platform != "win32":
                    popen_kwargs["start_new_session"] = True

                tail_logs: deque[str] = deque(maxlen=60)

                def _consume_sd_line(line_s: str) -> None:
                    s = line_s.strip()
                    if not s:
                        return
                    tail_logs.append(s)
                    ms = step_re.search(s)
                    if ms and on_progress:
                        cur_s, tot_s = int(ms.group(1)), max(1, int(ms.group(2)))
                        if tot_s <= max(eff_steps * 2, 100):
                            on_progress(min(0.96, cur_s / tot_s), f"正在采样生成 {cur_s}/{tot_s} 步…")

                def _set_sd_proc(p_obj: Optional[subprocess.Popen]) -> None:
                    with self._lock:
                        self._sd_proc = p_obj

                try:
                    rc = _run_popen_with_line_reader(
                        cmd,
                        popen_kwargs,
                        cancel_event=cancel_event,
                        on_line=_consume_sd_line,
                        cancel_msg="已取消生图任务",
                        timeout=self.get_inference_timeout_s(),
                        on_proc_set=_set_sd_proc,
                    )
                except Exception:
                    out_path.unlink(missing_ok=True)
                    raise

                if rc == 0 and out_path.is_file() and out_path.stat().st_size > 0:
                    if cancel_event and cancel_event.is_set():
                        out_path.unlink(missing_ok=True)
                        raise InterruptedError("已取消生图任务")
                    final_w, final_h = int(width), int(height)
                    if exact_restore_wh is not None:
                        orig_w, orig_h = exact_restore_wh
                        act_box = letterbox_tracker.get("box")
                        need_unpad = act_box is not None and act_box != (0, 0, final_w, final_h)
                        if need_unpad or (orig_w, orig_h) != (final_w, final_h):
                            try:
                                with Image.open(out_path) as gen_im:
                                    work_im = gen_im.crop(act_box) if (need_unpad and gen_im.size == (final_w, final_h)) else gen_im
                                    restored = work_im.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
                                    restored.save(out_path, format="PNG")
                                final_w, final_h = orig_w, orig_h
                            except Exception:
                                pass
                        else:
                            final_w, final_h = orig_w, orig_h
                    if cancel_event and cancel_event.is_set():
                        out_path.unlink(missing_ok=True)
                        raise InterruptedError("已取消生图任务")
                    if out_fmt != "png":
                        try:
                            out_path = self._convert_image_output_format(out_path, out_fmt)
                        except Exception:
                            out_path.unlink(missing_ok=True)
                            raise
                    elapsed_s = round(time.perf_counter() - t0, 2)
                    return {
                        "image_path": str(out_path),
                        "width": final_w,
                        "height": final_h,
                        "steps": eff_steps,
                        "seed": actual_seed,
                        "format": out_fmt,
                        "elapsed_s": elapsed_s,
                    }
                out_path.unlink(missing_ok=True)
                if comp["sd_use_gpu"] and (not oom_retried) and self._is_vram_oom_log(list(tail_logs)):
                    oom_retried = True
                    if on_progress:
                        on_progress(0.05, "检测到显存紧张，已自动切换显存+内存分层卸载重试…")
                    attempts[idx_a:] = [(f, True) for f, _ in attempts[idx_a:]]
                    attempts.insert(idx_a, (m_flag, True))
                    continue
                if (not res_fallback_retried) and self._is_resolution_error_log(list(tail_logs)):
                    res_fallback_retried = True
                    fb_base = 512 if img_grid == 64 and "turbo" in low_name else (1024 if max(width, height) > 768 else 768)
                    if width > height * 1.2:
                        fb_w, fb_h = (768, 512) if fb_base == 512 else (1024, 576)
                    elif height > width * 1.2:
                        fb_w, fb_h = (512, 768) if fb_base == 512 else (576, 1024)
                    else:
                        fb_w, fb_h = fb_base, fb_base
                    if (fb_w, fb_h) == (width, height):
                        fb_w, fb_h = (fb_base, fb_base) if (width, height) != (fb_base, fb_base) else (512, 512)
                    if (fb_w, fb_h) != (width, height):
                        width, height = fb_w, fb_h
                        _prepare_all_ref_imgs(width, height)
                        if on_progress:
                            on_progress(0.06, f"当前模型不支持该非常规尺寸，已自动回退至兼容网格 {width}×{height} 重绘…")
                        attempts.insert(idx_a, (m_flag, force_off))
                        continue
                if idx_a < len(attempts):
                    continue
                err_summary = _extract_sd_root_error(list(tail_logs))
                raise RuntimeError(f"生图执行失败:\n{err_summary or '未生成输出图片'}")

            raise RuntimeError("生图执行失败")
        finally:
            shutil.rmtree(ref_tmp_dir, ignore_errors=True)

    @staticmethod
    def _is_resolution_error_log(lines: Sequence[str]) -> bool:
        joined = "\n".join(lines).lower()
        return any(
            k in joined
            for k in (
                "ggml_concat",
                "can't be concatenated",
                "cannot be concatenated",
                "shape mismatch",
                "dimension mismatch",
                "size mismatch",
                "invalid resolution",
                "unsupported resolution",
                "divisible by",
            )
        )

    @staticmethod
    def _is_vram_oom_log(lines: Sequence[str]) -> bool:
        joined = "\n".join(lines).lower()
        return any(
            k in joined
            for k in (
                "out of memory",
                "outofdevicememory",
                "vkerroroutofdevicememory",
                "failed to allocate",
                "cuda error",
                "not enough memory",
                "ggml_gallocr_reserve_n: failed",
            )
        )

    def _resolve_sd_vram_offload_plan(
        self,
        model_record: dict[str, Any],
        comp: dict[str, Any],
        *,
        width: int,
        height: int,
        video_frames: int = 1,
        vae_path: str = "",
    ) -> tuple[list[str], bool]:
        """返回 (预置显存卸载参数, 是否为可通过 --offload-to-cpu 节省显存的独立显卡架构)。"""
        if not comp.get("sd_use_gpu"):
            return [], False
        from services.gguf_model_service import detect_hardware_budget

        hw = detect_hardware_budget(gpu_device_id=int(comp.get("gpu_device_id", 0) or 0))
        if hw.get("is_unified_memory"):
            # Apple Silicon 统一内存下 RAM 与 VRAM 共享同一物理池，--offload-to-cpu 不能扩充总容量
            return [], False
        avail_vram = float(hw.get("free_vram_gb") or 0.0) or (float(hw.get("vram_gb") or 0.0) * 0.88)
        if avail_vram < 1.0:
            return [], True

        weight_bytes = 0
        seen_files: set[Path] = set()
        for key in (
            "model_path",
            "vae_path",
            "audio_vae_path",
            "te_path",
            "llm_vision_path",
            "embeddings_connectors_path",
            "clip_l_path",
            "clip_g_path",
            "clip_vision_path",
        ):
            p_str = str(model_record.get(key) or "").strip()
            if not p_str:
                continue
            p = Path(p_str)
            if p.is_file():
                rp = p.resolve()
                if rp not in seen_files:
                    seen_files.add(rp)
                    weight_bytes += p.stat().st_size
        if weight_bytes <= 0:
            weight_bytes = int(model_record.get("size_bytes") or 0)

        weight_gb = weight_bytes / (1024 ** 3)
        if int(video_frames) > 1:
            act_gb = 1.0 + (int(width) * int(height) * int(video_frames)) / float(max(1, 832 * 480 * 33)) * 1.35
        else:
            act_gb = 0.65 + (int(width) * int(height)) / float(1024 * 1024) * 0.55
        est_need_gb = weight_gb * 1.08 + act_gb
        if est_need_gb <= avail_vram * 0.90:
            return [], True
        # MiniMax-H3 原版视频 VAE 内置 256×256 分块与对应 RoPE 布局，显存紧张时仅做 --offload-to-cpu，
        # 不强加 --vae-tile-size 512x512 以避免视频画面出现规则小方块/网格伪影。
        if int(video_frames) > 1 and self._is_h3_native_tiled_video_vae(model_record, vae_path=vae_path):
            return ["--offload-to-cpu"], True
        return ["--offload-to-cpu", "--vae-tiling", "--vae-tile-size", "512x512", "--vae-tile-overlap", "0.25"], True

    def _resolve_sd_vram_offload_flags(
        self,
        model_record: dict[str, Any],
        comp: dict[str, Any],
        *,
        width: int,
        height: int,
        video_frames: int = 1,
        vae_path: str = "",
    ) -> list[str]:
        flags, _ = self._resolve_sd_vram_offload_plan(
            model_record, comp, width=width, height=height, video_frames=video_frames, vae_path=vae_path
        )
        return flags

    def generate_video(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        negative_prompt: str = "",
        width: int = 832,
        height: int = 480,
        duration_seconds: float = 0.0,
        video_frames: int = 17,
        fps: int = 0,
        steps: int = 15,
        cfg_scale: float = 0.0,
        seed: int = -1,
        sampling_method: str = "",
        init_image: Optional[Path] = None,
        end_image: Optional[Path] = None,
        ref_images: Optional[Sequence[Path | str]] = None,
        ref_videos: Optional[Sequence[Path | str]] = None,
        ref_audios: Optional[Sequence[Path | str]] = None,
        driving_audio: Optional[Path] = None,
        control_video: Optional[Path] = None,
        strict_source_size: bool = False,
        output_format: str = "",
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._active_sd_ops = int(getattr(self, "_active_sd_ops", 0)) + 1
        try:
            return self._generate_video_impl(
                model_record,
                prompt,
                negative_prompt=negative_prompt,
                width=width,
                height=height,
                duration_seconds=duration_seconds,
                video_frames=video_frames,
                fps=fps,
                steps=steps,
                cfg_scale=cfg_scale,
                seed=seed,
                sampling_method=sampling_method,
                init_image=init_image,
                end_image=end_image,
                ref_images=ref_images,
                ref_videos=ref_videos,
                ref_audios=ref_audios,
                driving_audio=driving_audio,
                control_video=control_video,
                strict_source_size=strict_source_size,
                output_format=output_format,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
        finally:
            with self._lock:
                self._active_sd_ops = max(0, int(getattr(self, "_active_sd_ops", 0)) - 1)

    def _generate_video_impl(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        negative_prompt: str = "",
        width: int = 832,
        height: int = 480,
        duration_seconds: float = 0.0,
        video_frames: int = 17,
        fps: int = 0,
        steps: int = 15,
        cfg_scale: float = 0.0,
        seed: int = -1,
        sampling_method: str = "",
        init_image: Optional[Path] = None,
        end_image: Optional[Path] = None,
        ref_images: Optional[Sequence[Path | str]] = None,
        ref_videos: Optional[Sequence[Path | str]] = None,
        ref_audios: Optional[Sequence[Path | str]] = None,
        driving_audio: Optional[Path] = None,
        control_video: Optional[Path] = None,
        strict_source_size: bool = False,
        output_format: str = "",
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        from services.gguf_model_service import GgufModelService, resolve_model_reference_policy

        sd_bin = self._resolve_engine_binary("sd_cpp")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"视频模型文件不存在: {model_path}")

        orig_vae_path = str(model_record.get("vae_path") or "").strip()
        has_any_visual_ref = bool(
            (init_image and Path(init_image).is_file())
            or (end_image and Path(end_image).is_file())
            or any(p and Path(p).is_file() for p in (ref_images or []))
            or any(p and (Path(p).is_file() or Path(p).is_dir()) for p in (ref_videos or []))
            or (control_video and (Path(control_video).is_file() or Path(control_video).is_dir()))
        )
        try:
            model_record = GgufModelService.instance(self.config_service).ensure_diffusion_companions(
                model_record,
                need_vision=has_any_visual_ref,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
        except InterruptedError:
            raise
        except Exception as comp_exc:
            raise RuntimeError(str(comp_exc)) from comp_exc

        meta = _enrich_record_gguf_meta(model_record)
        low_vid_name = f"{model_record.get('id', '')} {model_record.get('repo_id', '')} {model_path.name}".lower()
        is_h3_av = (
            str(meta.get("architecture") or "").lower() == "ltx2"
            or meta.get("tensor_family") == "minimax_h3_av"
            or any(k in low_vid_name for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3"))
        )
        is_h3_native_tiled = self._is_h3_native_tiled_video_vae(
            model_record, meta=meta, model_path=model_path, vae_path=orig_vae_path
        )
        spatial_grid, vid_min_px, _ = _resolve_diffusion_spatial_grid(model_record, "video_gen")
        auto_vid_dims = int(width or 0) <= 0 or int(height or 0) <= 0
        if not auto_vid_dims:
            width = max(vid_min_px, min(1920, int(round(int(width) / float(spatial_grid))) * spatial_grid))
            height = max(vid_min_px, min(1920, int(round(int(height) / float(spatial_grid))) * spatial_grid))
        steps = max(1, min(100, int(steps)))
        ref_policy = resolve_model_reference_policy(model_record)
        v_mode = str(ref_policy.get("mode") or "first_frame")
        max_v_imgs = int(ref_policy.get("max_images") or 0)
        max_v_vids = int(ref_policy.get("max_videos") or 0)
        max_v_auds = int(ref_policy.get("max_audios") or 0)
        title_for_err = str(model_record.get("title") or model_path.stem)

        has_init = bool(init_image and Path(init_image).is_file())
        has_end = bool(end_image and Path(end_image).is_file())
        in_ref_imgs = [Path(p) for p in (ref_images or []) if p and Path(p).is_file()]
        if v_mode == "ref2va" and has_init and Path(init_image) not in in_ref_imgs:
            in_ref_imgs.insert(0, Path(init_image))
            has_init = False
        in_ref_vids = [Path(p) for p in (ref_videos or []) if p and (Path(p).is_file() or Path(p).is_dir())]
        if control_video and (Path(control_video).is_file() or Path(control_video).is_dir()):
            if v_mode == "ref2va" and Path(control_video) not in in_ref_vids:
                in_ref_vids.append(Path(control_video))
                control_video = None
        has_ctrl_vid = bool(control_video and (Path(control_video).is_file() or Path(control_video).is_dir()))
        in_ref_auds = [Path(p) for p in (ref_audios or []) if p and Path(p).is_file()]
        has_drv_aud = bool(driving_audio and Path(driving_audio).is_file())
        if v_mode == "ref2va" and has_drv_aud and Path(driving_audio) not in in_ref_auds:
            in_ref_auds.insert(0, Path(driving_audio))
            has_drv_aud = False

        if max_v_imgs <= 0 and (has_init or has_end or in_ref_imgs):
            raise ValueError(f"当前模型（{title_for_err}）为纯文生视频架构（T2V），不支持传入参考图片。")
        if has_end and not ref_policy.get("supports_end_image"):
            raise ValueError(f"当前模型（{title_for_err}）不支持尾帧图（--end-img），仅首尾帧变体（FLF2V / FL2VA）支持。")
        if v_mode != "ref2va" and len(in_ref_imgs) > (1 if not has_init else 0):
            if ref_policy.get("supports_end_image"):
                raise ValueError(f"当前模型（{title_for_err}）最多支持 1 张首帧图（尾帧请放入尾帧槽位）。")
            raise ValueError(f"当前模型（{title_for_err}）最多支持 {max_v_imgs} 张参考图片。")
        if v_mode == "ref2va" and len(in_ref_imgs) > max_v_imgs:
            raise ValueError(f"当前模型最多支持 {max_v_imgs} 张参考图片（当前传入 {len(in_ref_imgs)} 张）。")
        if (in_ref_vids or has_ctrl_vid) and max_v_vids <= 0:
            raise ValueError(f"当前模型（{title_for_err}）不支持视频参考输入（仅 Ref2VA 或动作控制变体支持）。")
        total_vids = len(in_ref_vids) + (1 if has_ctrl_vid and Path(control_video) not in in_ref_vids else 0)
        if total_vids > max_v_vids:
            raise ValueError(f"当前模型最多支持 {max_v_vids} 段参考视频（当前传入 {total_vids} 段）。")
        if (in_ref_auds or has_drv_aud) and max_v_auds <= 0:
            raise ValueError(f"当前模型（{title_for_err}）不支持音频参考输入（仅 Ref2VA 或 S2V 音频驱动变体支持）。")
        total_auds = len(in_ref_auds) + (1 if has_drv_aud and Path(driving_audio) not in in_ref_auds else 0)
        if total_auds > max_v_auds:
            raise ValueError(f"当前模型最多支持 {max_v_auds} 段参考音频（当前传入 {total_auds} 段）。")

        if v_mode == "control_video" and not has_ctrl_vid and in_ref_vids:
            control_video = in_ref_vids[0]
            has_ctrl_vid = True
            in_ref_vids = []
        if v_mode == "speech_to_video" and not has_drv_aud and in_ref_auds:
            driving_audio = in_ref_auds[0]
            has_drv_aud = True
            in_ref_auds = []

        if auto_vid_dims:
            width, height, _ = resolve_adaptive_media_dimensions(
                capability="video_gen",
                model_record=model_record,
                prompt=prompt,
                init_image=Path(init_image) if has_init else None,
                ref_images=in_ref_imgs,
                end_image=Path(end_image) if has_end else None,
                ref_videos=in_ref_vids,
                control_video=Path(control_video) if has_ctrl_vid else None,
                strict_source_size=bool(strict_source_size),
            )

        ff_bin, fp_bin = self._resolve_ffmpeg_tools()
        eff_dur_sec = float(duration_seconds or 0.0)
        eff_vid_frames_in = int(video_frames or 0)
        if eff_dur_sec <= 0.0 and eff_vid_frames_in <= 0:
            # 自适应跟随参考视频 / 控制视频 / 驱动音频时长（限制在安全区间 0.5~6.0 秒，无参考默认 1.0 秒）
            probed_dur = 0.0
            if has_ctrl_vid and control_video is not None:
                probed_dur = probe_video_duration_seconds(control_video)
            elif in_ref_vids:
                probed_dur = probe_video_duration_seconds(in_ref_vids[0])
            elif has_drv_aud and driving_audio is not None:
                probed_dur = probe_audio_duration_seconds(Path(driving_audio), ffprobe_bin=fp_bin)
            elif in_ref_auds:
                probed_dur = probe_audio_duration_seconds(in_ref_auds[0], ffprobe_bin=fp_bin)
            eff_dur_sec = max(0.5, min(6.0, probed_dur)) if probed_dur > 0.2 else 1.0

        arch = str(meta.get("architecture") or "").lower()
        layout = str(meta.get("diffusion_layout") or "")
        eff_cfg = float(cfg_scale) if float(cfg_scale or 0.0) > 0 else (1.0 if is_h3_av else 5.0)
        eff_steps = (
            (4 if ("ref2va" in low_vid_name and "turbo" in low_vid_name and int(steps) == 15) else (8 if ("turbo" in low_vid_name and int(steps) == 15) else int(steps)))
            if is_h3_av
            else int(steps)
        )
        eff_frames, eff_fps, actual_duration_s = resolve_video_timing(
            model_record,
            duration_seconds=eff_dur_sec,
            video_frames=eff_vid_frames_in,
            fps=fps,
        )

        self.unload_model(force=False)

        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        actual_seed = seed if seed >= 0 else random.randint(1, 2_147_483_647)

        ffmpeg_bin_dir = str(ff_bin.parent) if ff_bin is not None else ""
        has_ffmpeg = ff_bin is not None
        explicit_fmt_raw = str(output_format or "").strip().lower().lstrip(".")
        if explicit_fmt_raw and explicit_fmt_raw not in _VIDEO_OUTPUT_FORMATS:
            raise ValueError(f"不支持的视频输出格式: {explicit_fmt_raw}（支持: {', '.join(_VIDEO_OUTPUT_FORMATS)}）")
        if explicit_fmt_raw in ("mp4", "mov", "mkv", "webm", "gif") and not has_ffmpeg:
            raise EngineNotInstalledError(
                "ffmpeg",
                f"导出 {explicit_fmt_raw.upper()} 视频格式需要本地 FFmpeg 组件支持，请在「扩展管理」中安装 FFmpeg，或改用 WebP 输出",
            )
        if explicit_fmt_raw == "webp":
            target_vid_fmt = "webp"
            sd_out_ext = ".webp"
        elif has_ffmpeg:
            target_vid_fmt = explicit_fmt_raw or "mp4"
            sd_out_ext = ".mp4"
        else:
            target_vid_fmt = "webp"
            sd_out_ext = ".webp"
        out_path = out_dir / f"vid_{int(time.time())}_{actual_seed}_{uuid.uuid4().hex[:6]}{sd_out_ext}"

        vae_path = str(model_record.get("vae_path") or "").strip()
        audio_vae_path = str(model_record.get("audio_vae_path") or "").strip()
        te_path = str(model_record.get("te_path") or "").strip()
        te_kind = str(model_record.get("te_kind") or ("llm" if is_h3_av else "t5xxl")).strip()
        llm_vis_path = str(model_record.get("llm_vision_path") or "").strip()
        connectors_path = str(model_record.get("embeddings_connectors_path") or "").strip()
        clip_l_path = str(model_record.get("clip_l_path") or "").strip()
        clip_g_path = str(model_record.get("clip_g_path") or "").strip()
        clip_vis_path = str(model_record.get("clip_vision_path") or "").strip()
        has_split = any(
            p and Path(p).is_file()
            for p in (vae_path, audio_vae_path, te_path, llm_vis_path, connectors_path, clip_l_path, clip_g_path)
        )
        use_diff_flag = (layout != "bundled") and (has_split or layout == "standalone_dit")

        comp = self.resolve_compute_policy(str(model_record.get("id") or ""))
        vid_offload_flags, can_vid_discrete_offload = self._resolve_sd_vram_offload_plan(
            model_record, comp, width=int(width), height=int(height), video_frames=int(eff_frames), vae_path=orig_vae_path
        )
        ref_tmp_dir = Path(tempfile.mkdtemp(prefix="mtools_sdvid_ref_"))
        try:
            cmd = [
                str(sd_bin),
                "-M", "vid_gen",
                "--diffusion-model" if use_diff_flag else "-m", str(model_path),
                "-p", prompt,
                "-W", str(int(width)),
                "-H", str(int(height)),
                "--video-frames", str(int(eff_frames)),
                "--fps", str(int(eff_fps)),
                "--steps", str(int(eff_steps)),
                "--cfg-scale", f"{eff_cfg:.2f}",
                "--sampling-method", (sampling_method.strip() or "euler"),
                "-s", str(actual_seed),
                "-o", str(out_path),
            ]
            if not comp["sd_use_gpu"]:
                cmd.extend(["--backend", "cpu"])
            elif int(comp["gpu_device_id"]) > 0 and sys.platform != "darwin":
                dev_tag = self._resolve_sd_multi_gpu_backend_tag(comp)
                if dev_tag:
                    cmd.extend(["--backend", dev_tag])
            if int(comp["effective_threads"]) > 0:
                cmd.extend(["-t", str(int(comp["effective_threads"]))])
            if "--offload-to-cpu" in vid_offload_flags:
                cmd.append("--offload-to-cpu")
            if (not is_h3_native_tiled) and (int(width) * int(height) > 512 * 512 or "--vae-tiling" in vid_offload_flags):
                cmd.extend(["--vae-tiling", "--vae-tile-size", "512x512", "--vae-tile-overlap", "0.25"])
            if is_h3_av:
                cmd.append("--diffusion-fa")
            elif arch == "wan" or _WAN_MODEL_RE.search(model_path.name.lower()):
                cmd.extend(["--flow-shift", "3.0"])
            if vae_path and Path(vae_path).is_file():
                cmd.extend(["--vae", vae_path])
            if audio_vae_path and Path(audio_vae_path).is_file():
                cmd.extend(["--audio-vae", audio_vae_path])
            if te_path and Path(te_path).is_file():
                eff_te_flag = te_kind or "t5xxl"
                if any(k in Path(te_path).name.lower() for k in ("umt5", "t5xxl", "t5-v1_1", "t5_v1_1")):
                    eff_te_flag = "t5xxl"
                cmd.extend([f"--{eff_te_flag}", te_path])
            if llm_vis_path and Path(llm_vis_path).is_file():
                cmd.extend(["--llm_vision", llm_vis_path])
            if (
                connectors_path
                and Path(connectors_path).is_file()
                and "32b" not in Path(te_path).name.lower()
            ):
                cmd.extend(["--embeddings-connectors", connectors_path])
            if clip_l_path and Path(clip_l_path).is_file():
                cmd.extend(["--clip_l", clip_l_path])
            if clip_g_path and Path(clip_g_path).is_file():
                cmd.extend(["--clip_g", clip_g_path])
            if clip_vis_path and Path(clip_vis_path).is_file():
                cmd.extend(["--clip_vision", clip_vis_path])
            if negative_prompt.strip():
                cmd.extend(["-n", negative_prompt.strip()])

            if v_mode == "ref2va":
                for idx_i, rp in enumerate(in_ref_imgs):
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消视频生成")
                    norm_i = prepare_reference_image_for_sd(
                        rp, ref_tmp_dir, role="ref_images",
                        max_side=int(ref_policy.get("max_image_side") or 1280), idx=idx_i,
                    )
                    cmd.extend(["-r", str(norm_i)])
                max_v_dur = float(ref_policy.get("max_video_duration_s") or 10.0)
                paired_vid_auds: list[Optional[Path]] = []
                for idx_v, vp in enumerate(in_ref_vids):
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消视频生成")
                    norm_v = prepare_reference_video_for_sd(
                        vp, ref_tmp_dir, role="ref_videos",
                        target_fps=int(ref_policy.get("target_video_fps") or 24),
                        max_duration_s=max_v_dur,
                        ffmpeg_bin=ff_bin, idx=idx_v,
                    )
                    cmd.extend(["--ref-video", str(norm_v)])
                    vid_aud = extract_reference_video_audio_wav(
                        vp, ref_tmp_dir, max_duration_s=max_v_dur, ffmpeg_bin=ff_bin, idx=idx_v,
                    )
                    paired_vid_auds.append(vid_aud)
                if any(a is not None for a in paired_vid_auds):
                    for idx_v, vid_aud in enumerate(paired_vid_auds):
                        if vid_aud is None:
                            dur_pad = min(max_v_dur, max(0.5, probe_video_duration_seconds(in_ref_vids[idx_v]) or 1.0))
                            vid_aud = _write_silent_wav(ref_tmp_dir / f"norm_refvid_aud_pad_{idx_v}.wav", duration_s=dur_pad)
                        cmd.extend(["--ref-video-audio", str(vid_aud)])
                for idx_a, ap in enumerate(in_ref_auds):
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消视频生成")
                    norm_a, _, _ = prepare_reference_audio(
                        ap, ref_tmp_dir, role="ref_audios",
                        min_duration_s=float(ref_policy.get("min_audio_duration_s") or 0.5),
                        max_duration_s=float(ref_policy.get("max_audio_duration_s") or 30.0),
                        target_sr=24000, ffmpeg_bin=ff_bin, ffprobe_bin=fp_bin, idx=idx_a,
                    )
                    cmd.extend(["--ref-audio", str(norm_a)])
            else:
                eff_first = Path(init_image) if has_init else (in_ref_imgs[0] if in_ref_imgs else None)
                if eff_first is not None:
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消视频生成")
                    norm_first = prepare_reference_image_for_sd(
                        eff_first, ref_tmp_dir, role="first_frame",
                        target_w=width, target_h=height, idx=0,
                    )
                    cmd.extend(["-i", str(norm_first)])
                if has_end and end_image is not None:
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消视频生成")
                    norm_end = prepare_reference_image_for_sd(
                        Path(end_image), ref_tmp_dir, role="end_frame",
                        target_w=width, target_h=height, idx=1,
                    )
                    cmd.extend(["--end-img", str(norm_end)])
                if has_ctrl_vid and control_video is not None:
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消视频生成")
                    norm_cv = prepare_reference_video_for_sd(
                        Path(control_video), ref_tmp_dir, role="control_video",
                        target_w=width, target_h=height, target_fps=eff_fps,
                        max_duration_s=float(ref_policy.get("max_video_duration_s") or 12.0),
                        ffmpeg_bin=ff_bin, idx=0,
                    )
                    cmd.extend(["--control-video", str(norm_cv)])
                if has_drv_aud and driving_audio is not None:
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消视频生成")
                    norm_da, _, _ = prepare_reference_audio(
                        Path(driving_audio), ref_tmp_dir, role="driving_audio",
                        min_duration_s=float(ref_policy.get("min_audio_duration_s") or 0.5),
                        max_duration_s=float(ref_policy.get("max_audio_duration_s") or 30.0),
                        target_sr=16000, ffmpeg_bin=ff_bin, ffprobe_bin=fp_bin, idx=0,
                    )
                    cmd.extend(["--audio", str(norm_da)])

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
            vid_cmds_to_run = [cmd]
            vid_oom_retried = ("--offload-to-cpu" in cmd) or (not can_vid_discrete_offload)
            tail_logs: deque[str] = deque(maxlen=60)
            while vid_cmds_to_run:
                run_cmd_v = vid_cmds_to_run.pop(0)
                if cancel_event and cancel_event.is_set():
                    out_path.unlink(missing_ok=True)
                    raise InterruptedError("已取消视频生成")
                out_path.unlink(missing_ok=True)
                tail_logs.clear()
                sampling_done = False

                def _consume_vid_line(line_s: str) -> None:
                    nonlocal sampling_done
                    s = line_s.strip()
                    if not s:
                        return
                    tail_logs.append(s)
                    ms = step_re.search(s)
                    if ms and on_progress:
                        cur_s, tot_s = int(ms.group(1)), max(1, int(ms.group(2)))
                        if not sampling_done and tot_s == int(eff_steps):
                            on_progress(min(0.76, 0.05 + 0.71 * (cur_s / tot_s)), f"正在合成视频潜空间（第 {cur_s}/{tot_s} 步）…")
                            if cur_s >= tot_s:
                                sampling_done = True
                        elif sampling_done and tot_s <= 64:
                            on_progress(min(0.97, 0.78 + 0.19 * (cur_s / tot_s)), f"正在解码视频画面（分块 {cur_s}/{tot_s}）…")

                def _set_sd_proc_v(p_obj: Optional[subprocess.Popen]) -> None:
                    with self._lock:
                        self._sd_proc = p_obj

                try:
                    rc_v = _run_popen_with_line_reader(
                        run_cmd_v,
                        popen_kwargs,
                        cancel_event=cancel_event,
                        on_line=_consume_vid_line,
                        cancel_msg="已取消视频生成",
                        timeout=self.get_inference_timeout_s(),
                        on_proc_set=_set_sd_proc_v,
                    )
                except Exception:
                    out_path.unlink(missing_ok=True)
                    raise

                if rc_v == 0 and out_path.is_file() and out_path.stat().st_size > 0:
                    if cancel_event and cancel_event.is_set():
                        out_path.unlink(missing_ok=True)
                        raise InterruptedError("已取消视频生成")
                    if target_vid_fmt != out_path.suffix.lower().lstrip("."):
                        if on_progress:
                            on_progress(0.97, f"正在封装/转码为 {target_vid_fmt.upper()} 格式…")
                        try:
                            out_path = self._convert_video_output_format(
                                out_path, target_vid_fmt, ff_bin, fps=int(eff_fps), cancel_event=cancel_event
                            )
                        except Exception:
                            out_path.unlink(missing_ok=True)
                            raise
                    return {
                        "video_path": str(out_path),
                        "width": width,
                        "height": height,
                        "frames": eff_frames,
                        "fps": eff_fps,
                        "seed": actual_seed,
                        "format": target_vid_fmt,
                        "duration_s": actual_duration_s,
                        "elapsed_s": round(time.perf_counter() - t0, 1),
                    }
                out_path.unlink(missing_ok=True)
                if comp["sd_use_gpu"] and (not vid_oom_retried) and self._is_vram_oom_log(list(tail_logs)):
                    vid_oom_retried = True
                    if on_progress:
                        on_progress(0.04, "检测到显存紧张，已自动启用显存+内存分层卸载重试…")
                    retry_v_cmd = list(run_cmd_v) + ["--offload-to-cpu"]
                    if (not is_h3_native_tiled) and "--vae-tiling" not in retry_v_cmd:
                        retry_v_cmd.extend(["--vae-tiling", "--vae-tile-size", "512x512", "--vae-tile-overlap", "0.25"])
                    vid_cmds_to_run.append(retry_v_cmd)
                    continue
            err_summary = _extract_sd_root_error(list(tail_logs))
            raise RuntimeError(f"视频生成失败:\n{err_summary or '未生成输出视频文件'}")
        finally:
            shutil.rmtree(ref_tmp_dir, ignore_errors=True)
