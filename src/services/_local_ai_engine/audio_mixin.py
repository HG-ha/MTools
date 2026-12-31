# -*- coding: utf-8 -*-
"""llama-tts 本地语音合成、声音克隆、音乐生成与原生试听 Mixin。"""

from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import queue
import random
import shutil
import sys
import tempfile
import threading
import time
import uuid
import wave
from typing import Any, Callable, Optional, Sequence
from services.extension_store import get_extension_store
from ._compat import subprocess
from .diffusion_mixin import _run_ffmpeg_cancelable
from .media_preprocess import EngineNotInstalledError, EngineUpgradeRequiredError, prepare_reference_audio
from .web_and_runtime_utils import _build_lib_env, _terminate_proc_tree, _enrich_record_gguf_meta


class AudioRuntimeMixin:
    """llama-tts 本地语音合成、零样本声音克隆、AI 编曲与 FFmpeg 后处理。"""

    def _resolve_ffmpeg_tools(self) -> tuple[Optional[Path], Optional[Path]]:
        """定位已安装的 FFmpeg / FFprobe 可执行文件（优先使用扩展管理目录，回退系统 PATH）。"""
        exe_sfx = ".exe" if sys.platform == "win32" else ""
        try:
            info = get_extension_store(self.config_service).inspect("ffmpeg")
            if info.state in ("installed", "external") and info.path:
                ff = Path(info.path)
                if ff.is_file():
                    probe = ff.parent / f"ffprobe{exe_sfx}"
                    return ff, (probe if probe.is_file() else None)
        except Exception:
            pass
        sys_ff = shutil.which("ffmpeg")
        sys_probe = shutil.which("ffprobe")
        return (Path(sys_ff) if sys_ff else None), (Path(sys_probe) if sys_probe else None)

    @staticmethod
    def _build_atempo_filter(speed: float) -> str:
        """构建保调变速的 FFmpeg atempo 滤镜链（每级严格落在 [0.5, 2.0] 安全区间）。"""
        rem = max(0.25, min(4.0, float(speed)))
        stages: list[str] = []
        while rem > 2.0 + 1e-4:
            stages.append("atempo=2.0")
            rem /= 2.0
        while rem < 0.5 - 1e-4:
            stages.append("atempo=0.5")
            rem /= 0.5
        stages.append(f"atempo={rem:.4f}")
        return ",".join(stages)

    @staticmethod
    def _resample_wav_stdlib(
        src_wav: Path,
        dst_wav: Path,
        *,
        target_sr: int = 0,
        target_channels: int = 0,
    ) -> tuple[int, int, float]:
        """无 FFmpeg 时的纯标准库 16-bit PCM WAV 重采样与声道转换兜底。"""
        import array

        with wave.open(str(src_wav), "rb") as wf:
            in_ch = wf.getnchannels() or 1
            sampwidth = wf.getsampwidth() or 2
            in_sr = wf.getframerate() or 24000
            n_frames = wf.getnframes()
            raw_bytes = wf.readframes(n_frames)

        out_sr = target_sr if target_sr > 0 else in_sr
        out_ch = target_channels if target_channels in (1, 2) else in_ch
        if sampwidth != 2 or (out_sr == in_sr and out_ch == in_ch):
            if src_wav != dst_wav:
                shutil.copy2(src_wav, dst_wav)
            dur = round(n_frames / float(in_sr), 2) if in_sr > 0 else 0.0
            return in_sr, in_ch, dur

        samples = array.array("h")
        samples.frombytes(raw_bytes)
        if sys.byteorder != "little":
            samples.byteswap()

        # 拆分为各声道独立序列
        total_frames = len(samples) // max(1, in_ch)
        ch_data: list[list[int]] = [
            [samples[i * in_ch + c] for i in range(total_frames)]
            for c in range(in_ch)
        ]
        if out_ch == 1 and in_ch >= 2:
            mono = [int((ch_data[0][i] + ch_data[1][i]) // 2) for i in range(total_frames)]
            ch_data = [mono]
        elif out_ch == 2 and in_ch == 1:
            ch_data = [ch_data[0], list(ch_data[0])]
        else:
            out_ch = len(ch_data)

        if out_sr != in_sr and total_frames > 1:
            out_frames = max(1, int(round(total_frames * (float(out_sr) / float(in_sr)))))
            ratio = float(total_frames - 1) / float(max(1, out_frames - 1))
            resampled: list[list[int]] = []
            for seq in ch_data:
                new_seq: list[int] = []
                last_idx = total_frames - 1
                for j in range(out_frames):
                    pos = j * ratio
                    idx = int(pos)
                    if idx >= last_idx:
                        new_seq.append(seq[last_idx])
                    else:
                        frac = pos - idx
                        val = int(round(seq[idx] * (1.0 - frac) + seq[idx + 1] * frac))
                        new_seq.append(max(-32768, min(32767, val)))
                resampled.append(new_seq)
            ch_data = resampled
            total_frames = out_frames

        interleaved = array.array("h", [0] * (total_frames * out_ch))
        for c in range(out_ch):
            seq = ch_data[c]
            for i in range(total_frames):
                interleaved[i * out_ch + c] = seq[i]
        if sys.byteorder != "little":
            interleaved.byteswap()

        with wave.open(str(dst_wav), "wb") as out_wf:
            out_wf.setnchannels(out_ch)
            out_wf.setsampwidth(2)
            out_wf.setframerate(out_sr)
            out_wf.writeframes(interleaved.tobytes())

        dur = round(total_frames / float(out_sr), 2) if out_sr > 0 else 0.0
        return out_sr, out_ch, dur

    @staticmethod
    def _probe_audio_metadata(
        audio_path: Path,
        ffprobe_bin: Optional[Path],
        *,
        fallback_sr: int = 24000,
        fallback_ch: int = 1,
        fallback_dur: float = 0.0,
    ) -> tuple[int, int, float]:
        """探测最终音频产物的真实采样率、声道数与秒数。"""
        if audio_path.suffix.lower() == ".wav":
            try:
                with wave.open(str(audio_path), "rb") as wf:
                    sr = wf.getframerate() or fallback_sr
                    ch = wf.getnchannels() or fallback_ch
                    dur = round(wf.getnframes() / float(sr), 2) if sr > 0 else fallback_dur
                    return sr, ch, dur
            except Exception:
                pass
        if ffprobe_bin and ffprobe_bin.is_file():
            try:
                res = subprocess.run(
                    [
                        str(ffprobe_bin),
                        "-v", "quiet",
                        "-print_format", "json",
                        "-show_format",
                        "-show_streams",
                        str(audio_path),
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if res.returncode == 0 and res.stdout:
                    info = json.loads(res.stdout)
                    sr = fallback_sr
                    ch = fallback_ch
                    dur = fallback_dur
                    for st in info.get("streams") or []:
                        if st.get("codec_type") == "audio":
                            if st.get("sample_rate"):
                                sr = int(st["sample_rate"])
                            if st.get("channels"):
                                ch = int(st["channels"])
                            if st.get("duration"):
                                dur = round(float(st["duration"]), 2)
                            break
                    fmt_info = info.get("format") or {}
                    if fmt_info.get("duration"):
                        dur = round(float(fmt_info["duration"]), 2)
                    return sr, ch, dur
            except Exception:
                pass
        return fallback_sr, fallback_ch, fallback_dur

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
        duration_seconds: float = 0.0,
        target_sample_rate: int = 0,
        audio_format: str = "wav",
        channels: int = 0,
        speed: float = 1.0,
        temperature: Optional[float] = None,
        top_p: Optional[float] = None,
        top_k: Optional[int] = None,
        repeat_penalty: Optional[float] = None,
        seed: int = -1,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._active_tts_ops = int(getattr(self, "_active_tts_ops", 0)) + 1
        try:
            return self._generate_audio_impl(
                model_record,
                prompt,
                voice=voice,
                lang=lang,
                speaker_file=speaker_file,
                speaker_text=speaker_text,
                music_tags=music_tags,
                max_tokens=max_tokens,
                duration_seconds=duration_seconds,
                target_sample_rate=target_sample_rate,
                audio_format=audio_format,
                channels=channels,
                speed=speed,
                temperature=temperature,
                top_p=top_p,
                top_k=top_k,
                repeat_penalty=repeat_penalty,
                seed=seed,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
        finally:
            with self._lock:
                self._active_tts_ops = max(0, int(getattr(self, "_active_tts_ops", 0)) - 1)

    def _generate_audio_impl(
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
        duration_seconds: float = 0.0,
        target_sample_rate: int = 0,
        audio_format: str = "wav",
        channels: int = 0,
        speed: float = 1.0,
        temperature: Optional[float] = None,
        top_p: Optional[float] = None,
        top_k: Optional[int] = None,
        repeat_penalty: Optional[float] = None,
        seed: int = -1,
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

        fmt = str(audio_format or "wav").strip().lower().lstrip(".")
        if fmt not in ("wav", "mp3", "flac", "m4a"):
            fmt = "wav"
        target_sr = max(8000, min(192000, int(target_sample_rate))) if int(target_sample_rate or 0) > 0 else 0
        target_ch = int(channels) if int(channels or 0) in (1, 2) else 0
        spd = max(0.5, min(2.0, float(1.0 if speed is None or speed == "" else speed)))

        ffmpeg_bin, ffprobe_bin = self._resolve_ffmpeg_tools()
        if ffmpeg_bin is None and (fmt != "wav" or abs(spd - 1.0) >= 0.02):
            need_desc = f"导出 {fmt.upper()} 格式" if fmt != "wav" else f"{spd:g}x 保调变速"
            raise EngineNotInstalledError(
                "ffmpeg",
                f"{need_desc}需要本地 FFmpeg 组件支持，请在「扩展管理」中安装 FFmpeg，或改用 WAV 原速输出",
            )

        meta = _enrich_record_gguf_meta(model_record)
        native_ctx = int(meta.get("context_length") or 0)
        cap = str(model_record.get("capability") or "tts")
        low_id = f"{model_record.get('id', '')} {model_path.name}".lower()

        # 大尺寸音乐模型生成前释放常驻对话模型，避免争抢内存
        if cap == "music_gen":
            self.unload_model()

        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        prefix = "music" if cap == "music_gen" else ("clone" if speaker_file else "tts")
        stem = f"{prefix}_{int(time.time())}_{random.randint(1000, 9999)}_{uuid.uuid4().hex[:6]}"
        out_wav = out_dir / f"{stem}.wav"

        final_prompt = prompt.strip()
        if cap == "music_gen" and "[tags]" not in final_prompt.lower():
            tags_line = music_tags.strip() or "Genre: acoustic pop, warm melody, stereo studio quality, 96 BPM"
            final_prompt = f"[Tags]\n{tags_line}\n[Lyrics]\n{final_prompt}"

        arch_low = str(meta.get("architecture") or "").strip().lower()
        proj_low = str(meta.get("projector_type") or "").strip().lower()
        is_kokoro = (arch_low == "kokoro" or proj_low == "kokoro" or "kokoro" in low_id) and cap != "music_gen"
        kokoro_ipa_chunks: list[str] = []
        kokoro_eff_voice = voice.strip()
        if is_kokoro:
            from .kokoro_g2p import (
                concat_wav_files,
                convert_zh_bilingual_to_kokoro_ipa,
                has_cjk_text,
                has_japanese_kana,
                pick_default_kokoro_voice,
                split_kokoro_ipa_chunks,
            )

            lang_norm = lang.strip().lower()
            is_zh_prompt = has_cjk_text(final_prompt) or lang_norm in ("zh", "zh-cn", "zh-tw", "yue", "cmn")
            is_ja_prompt = (not is_zh_prompt) and (has_japanese_kana(final_prompt) or lang_norm == "ja")
            if not kokoro_eff_voice:
                kokoro_eff_voice = pick_default_kokoro_voice(
                    list(meta.get("embedded_voices") or []),
                    prefer_zh=is_zh_prompt,
                    prefer_ja=is_ja_prompt,
                )
            if is_zh_prompt and final_prompt:
                if on_progress:
                    on_progress(0.12, "正在转换中文/双语音素词典…")
                ipa_text = convert_zh_bilingual_to_kokoro_ipa(
                    final_prompt,
                    data_dir=Path(self.config_service.get_data_dir()),
                    model_path=model_path,
                )
                if ipa_text.strip():
                    kokoro_ipa_chunks = split_kokoro_ipa_chunks(ipa_text)

        comp = self.resolve_compute_policy(str(model_record.get("id") or ""))
        base_cmd = [str(tts_bin), "-m", str(model_path)]
        mmproj = str(model_record.get("mmproj_path") or "").strip()
        if mmproj and Path(mmproj).is_file():
            base_cmd.extend(["-mm", mmproj])

        ngl_tts_arg = str(comp.get("ngl_cli") or int(comp["effective_ngl"]))
        base_cmd.extend(["-ngl", ngl_tts_arg])
        if not kokoro_ipa_chunks:
            base_cmd.extend(["-p", final_prompt, "--output", str(out_wav)])
        if not comp["llama_use_gpu"]:
            base_cmd.extend(["--device", "none"])
        elif int(comp["gpu_device_id"]) > 0 and sys.platform != "darwin":
            base_cmd.extend(["-sm", "none", "-mg", str(int(comp["gpu_device_id"]))])
        if int(comp["effective_threads"]) > 0:
            base_cmd.extend(["-t", str(int(comp["effective_threads"]))])
        if temperature is not None and float(temperature) >= 0.0:
            base_cmd.extend(["--temp", f"{float(temperature):.3f}"])
        if top_p is not None and 0.0 < float(top_p) <= 1.0:
            base_cmd.extend(["--top-p", f"{float(top_p):.3f}"])
        if top_k is not None and int(top_k) > 0:
            base_cmd.extend(["--top-k", str(int(top_k))])
        if repeat_penalty is not None and float(repeat_penalty) > 0.0:
            base_cmd.extend(["--repeat-penalty", f"{float(repeat_penalty):.3f}"])
        if int(seed) >= 0:
            base_cmd.extend(["-s", str(int(seed))])

        opt_flags: list[str] = []
        speaker_tmp_dir: Optional[Path] = None
        tail_logs: deque[str] = deque(maxlen=45)
        try:
            if cap == "music_gen":
                # 神经音频 Codec 约 50 tokens/秒：优先显式 max_tokens，其次按用户指定秒数换算，默认 15 秒 (750 tokens)
                if int(max_tokens or 0) > 0:
                    eff_music_tokens = int(max_tokens)
                elif float(duration_seconds or 0.0) > 0:
                    eff_music_tokens = max(100, min(9000, int(round(float(duration_seconds) * 50.0))))
                else:
                    eff_music_tokens = 750
                if "yue2" in low_id and not voice.strip():
                    opt_flags.extend(["--tts-voice", "off"])
                elif voice.strip():
                    opt_flags.extend(["--tts-voice", voice.strip()])
                if eff_music_tokens + 1536 > 4096:
                    music_ctx = min(native_ctx, eff_music_tokens + 1536) if native_ctx > 0 else (eff_music_tokens + 1536)
                    base_cmd.extend(["-c", str(max(4096, music_ctx))])
                base_cmd.extend(["-n", str(eff_music_tokens)])
            else:
                from services.gguf_model_service import resolve_model_reference_policy

                aud_policy = resolve_model_reference_policy(model_record)
                tts_ctx = min(native_ctx, 4096) if native_ctx > 0 else 2048
                base_cmd.extend(["-c", str(max(512, tts_ctx))])
                if max_tokens > 0:
                    base_cmd.extend(["-n", str(max_tokens)])
                if speaker_file and Path(speaker_file).is_file():
                    if int(aud_policy.get("max_audios") or 0) <= 0:
                        raise ValueError(
                            f"当前语音模型（{model_record.get('title') or model_path.stem}）为固定音色模型，不支持上传外部参考音频克隆。"
                        )
                    speaker_tmp_dir = Path(tempfile.mkdtemp(prefix="mtools_tts_spk_"))
                    norm_spk, _, _ = prepare_reference_audio(
                        Path(speaker_file),
                        speaker_tmp_dir,
                        role="speaker_clone",
                        min_duration_s=float(aud_policy.get("min_audio_duration_s") or 0.8),
                        max_duration_s=float(aud_policy.get("max_audio_duration_s") or 25.0),
                        target_sr=24000,
                        ffmpeg_bin=ffmpeg_bin,
                        ffprobe_bin=ffprobe_bin,
                    )
                    base_cmd.extend(["--tts-speaker-file", str(norm_spk)])
                    if speaker_text.strip():
                        opt_flags.extend(["--tts-speaker-text", speaker_text.strip()])
                elif is_kokoro:
                    if kokoro_eff_voice:
                        base_cmd.extend(["--tts-voice", kokoro_eff_voice])
                    if kokoro_ipa_chunks:
                        base_cmd.extend(["--tts-lang", "zh"])
                    elif lang.strip():
                        opt_flags.extend(["--tts-lang", lang.strip()])
                else:
                    if voice.strip():
                        opt_flags.extend(["--tts-voice", voice.strip()])
                    if lang.strip():
                        supp_langs = meta.get("languages") or []
                        if not supp_langs or lang.strip().lower() in supp_langs:
                            opt_flags.extend(["--tts-lang", lang.strip()])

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

            def _run_tts_cmd_once(cmd_to_run: list[str], prog_base: float = 0.25, prog_span: float = 0.60) -> int:
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("已取消音频生成")
                tail_logs.clear()
                proc = subprocess.Popen(cmd_to_run, **popen_kwargs)
                with self._lock:
                    self._tts_proc = proc
                line_q: queue.Queue[Optional[bytes]] = queue.Queue()

                def _drain_stdout() -> None:
                    stream = proc.stdout
                    try:
                        if stream is not None:
                            for raw_line in iter(stream.readline, b""):
                                line_q.put(raw_line)
                    except Exception:
                        pass
                    finally:
                        try:
                            if stream is not None:
                                stream.close()
                        except Exception:
                            pass
                        line_q.put(None)

                reader_t = None
                if proc.stdout is not None:
                    reader_t = threading.Thread(target=_drain_stdout, daemon=True, name="tts-stdout-drain")
                    reader_t.start()
                eof_seen = proc.stdout is None
                inf_timeout_s = self.get_inference_timeout_s()
                deadline = (time.monotonic() + inf_timeout_s) if inf_timeout_s > 0 else None
                try:
                    while not eof_seen or proc.poll() is None:
                        if cancel_event and cancel_event.is_set():
                            _terminate_proc_tree(proc)
                            raise InterruptedError("已取消音频生成")
                        if deadline is not None and time.monotonic() >= deadline:
                            _terminate_proc_tree(proc)
                            raise TimeoutError(f"音频生成超时（超过 {int(inf_timeout_s)} 秒），已自动终止推理进程")
                        if eof_seen:
                            time.sleep(0.05)
                            continue
                        try:
                            item = line_q.get(timeout=0.1)
                        except queue.Empty:
                            continue
                        if item is None:
                            eof_seen = True
                            continue
                        line = item.decode("utf-8", errors="replace").strip()
                        if line:
                            tail_logs.append(line)
                            if on_progress:
                                low_l = line.lower()
                                if "generated " in low_l and "frames" in low_l:
                                    on_progress(min(0.92, prog_base + prog_span * 0.90), "正在解码合成波形…")
                                elif "embeddings required" in low_l or "prompt eval" in low_l:
                                    on_progress(min(0.88, prog_base + prog_span * 0.55), "正在推理声学特征…")
                                elif "threadpool init" in low_l:
                                    on_progress(min(0.80, prog_base + prog_span * 0.25), "引擎已就绪，正在合成语音…")
                    rc = proc.wait(timeout=10.0)
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消音频生成")
                    return int(rc or 0)
                finally:
                    with self._lock:
                        if self._tts_proc is proc:
                            self._tts_proc = None
                    _terminate_proc_tree(proc)
                    if reader_t is not None and reader_t.is_alive():
                        reader_t.join(timeout=1.0)

            def _rewrite_ngl_999(cmd_in: list[str]) -> Optional[list[str]]:
                if ngl_tts_arg != "auto":
                    return None
                low_out = "\n".join(tail_logs).lower()
                if not any(
                    tok in low_out
                    for tok in ("invalid argument: auto", "invalid value 'auto'", "invalid number")
                ):
                    return None
                patched = list(cmd_in)
                for i_c in range(len(patched) - 1):
                    if patched[i_c] == "-ngl" and patched[i_c + 1] == "auto":
                        patched[i_c + 1] = "999"
                        return patched
                return None

            try:
                if kokoro_ipa_chunks:
                    if len(kokoro_ipa_chunks) == 1:
                        chunk_cmd = [*base_cmd, *opt_flags, "-p", kokoro_ipa_chunks[0], "--output", str(out_wav)]
                        rc = _run_tts_cmd_once(chunk_cmd)
                        if rc != 0:
                            fb_cmd = _rewrite_ngl_999(chunk_cmd)
                            if fb_cmd is not None:
                                out_wav.unlink(missing_ok=True)
                                rc = _run_tts_cmd_once(fb_cmd)
                        if rc != 0:
                            out_wav.unlink(missing_ok=True)
                    else:
                        chunk_dir = Path(tempfile.mkdtemp(prefix="mtools_kokoro_chunks_"))
                        chunk_wavs: list[Path] = []
                        try:
                            total_c = len(kokoro_ipa_chunks)
                            for idx, c_ipa in enumerate(kokoro_ipa_chunks):
                                if cancel_event and cancel_event.is_set():
                                    raise InterruptedError("已取消音频生成")
                                c_wav = chunk_dir / f"seg_{idx:03d}.wav"
                                p_base = 0.20 + 0.65 * (idx / total_c)
                                p_span = 0.65 / total_c
                                if on_progress:
                                    on_progress(p_base, f"正在分段合成长语音 ({idx + 1}/{total_c})…")
                                chunk_cmd = [*base_cmd, *opt_flags, "-p", c_ipa, "--output", str(c_wav)]
                                rc = _run_tts_cmd_once(chunk_cmd, prog_base=p_base, prog_span=p_span)
                                if rc != 0:
                                    fb_cmd = _rewrite_ngl_999(chunk_cmd)
                                    if fb_cmd is not None:
                                        c_wav.unlink(missing_ok=True)
                                        rc = _run_tts_cmd_once(fb_cmd, prog_base=p_base, prog_span=p_span)
                                if rc == 0 and c_wav.is_file() and c_wav.stat().st_size > 128:
                                    chunk_wavs.append(c_wav)
                                else:
                                    c_wav.unlink(missing_ok=True)
                                    break
                            if len(chunk_wavs) == len(kokoro_ipa_chunks):
                                concat_wav_files(chunk_wavs, out_wav)
                        finally:
                            shutil.rmtree(chunk_dir, ignore_errors=True)
                else:
                    cmd_variants = [base_cmd + opt_flags]
                    if opt_flags:
                        cmd_variants.append(base_cmd)
                    idx_v = 0
                    ngl_retried = False
                    while idx_v < len(cmd_variants):
                        attempt_cmd = cmd_variants[idx_v]
                        idx_v += 1
                        rc = _run_tts_cmd_once(attempt_cmd)
                        if rc == 0 and out_wav.is_file() and out_wav.stat().st_size > 128:
                            break
                        out_wav.unlink(missing_ok=True)
                        if not ngl_retried:
                            fb_cmd = _rewrite_ngl_999(attempt_cmd)
                            if fb_cmd is not None:
                                ngl_retried = True
                                for j_v in range(idx_v, len(cmd_variants)):
                                    patched_rem = _rewrite_ngl_999(cmd_variants[j_v])
                                    if patched_rem is not None:
                                        cmd_variants[j_v] = patched_rem
                                cmd_variants.insert(idx_v, fb_cmd)
            except Exception:
                out_wav.unlink(missing_ok=True)
                raise
        finally:
            if speaker_tmp_dir is not None:
                shutil.rmtree(speaker_tmp_dir, ignore_errors=True)

        if cancel_event and cancel_event.is_set():
            out_wav.unlink(missing_ok=True)
            raise InterruptedError("已取消音频生成")

        if out_wav.is_file() and out_wav.stat().st_size > 128:
            native_sr, native_ch, native_dur = self._probe_audio_metadata(
                out_wav,
                ffprobe_bin,
                fallback_sr=24000,
                fallback_ch=2 if cap == "music_gen" else 1,
            )
            needs_post = (
                fmt != "wav"
                or abs(spd - 1.0) >= 0.02
                or (target_sr > 0 and target_sr != native_sr)
                or (target_ch in (1, 2) and target_ch != native_ch)
            )
            final_path = out_wav
            final_sr, final_ch, final_dur = native_sr, native_ch, native_dur

            if needs_post:
                if cancel_event and cancel_event.is_set():
                    out_wav.unlink(missing_ok=True)
                    raise InterruptedError("已取消音频生成")
                if on_progress:
                    on_progress(0.85, f"正在转换音频规格（{fmt.upper()}）…")
                if ffmpeg_bin is not None:
                    dst_path = out_dir / f"{stem}_post.wav" if fmt == "wav" else (out_dir / f"{stem}.{fmt}")
                    ff_cmd = [
                        str(ffmpeg_bin),
                        "-y",
                        "-hide_banner",
                        "-loglevel", "error",
                        "-i", str(out_wav),
                    ]
                    if abs(spd - 1.0) >= 0.02:
                        ff_cmd.extend(["-af", self._build_atempo_filter(spd)])
                    if target_sr > 0:
                        ff_cmd.extend(["-ar", str(target_sr)])
                    if target_ch in (1, 2):
                        ff_cmd.extend(["-ac", str(target_ch)])
                    if fmt == "wav":
                        ff_cmd.extend(["-c:a", "pcm_s16le"])
                    elif fmt == "mp3":
                        ff_cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])
                    elif fmt == "flac":
                        ff_cmd.extend(["-c:a", "flac"])
                    elif fmt == "m4a":
                        ff_cmd.extend(["-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"])
                    ff_cmd.append(str(dst_path))

                    try:
                        inf_timeout_s = self.get_inference_timeout_s()
                        ff_rc, ff_err = _run_ffmpeg_cancelable(
                            ff_cmd,
                            cancel_event=cancel_event,
                            timeout=inf_timeout_s,
                            err_label=f"音频后处理转码 ({fmt.upper()})",
                        )
                    except InterruptedError:
                        dst_path.unlink(missing_ok=True)
                        out_wav.unlink(missing_ok=True)
                        raise
                    except (TimeoutError, OSError) as exc:
                        dst_path.unlink(missing_ok=True)
                        out_wav.unlink(missing_ok=True)
                        raise RuntimeError(f"音频后处理转码失败 ({fmt.upper()}): {exc}") from exc
                    if cancel_event and cancel_event.is_set():
                        dst_path.unlink(missing_ok=True)
                        out_wav.unlink(missing_ok=True)
                        raise InterruptedError("已取消音频生成")
                    if ff_rc != 0 or not dst_path.is_file() or dst_path.stat().st_size <= 64:
                        dst_path.unlink(missing_ok=True)
                        out_wav.unlink(missing_ok=True)
                        err_txt = (ff_err or "").strip()[-240:]
                        raise RuntimeError(f"音频后处理转码失败 ({fmt.upper()}): {err_txt or 'FFmpeg 返回非零状态'}")
                    if fmt == "wav":
                        dst_path.replace(out_wav)
                        final_path = out_wav
                    else:
                        out_wav.unlink(missing_ok=True)
                        final_path = dst_path
                    est_dur = round(native_dur / spd, 2) if native_dur > 0 else 0.0
                    final_sr, final_ch, final_dur = self._probe_audio_metadata(
                        final_path,
                        ffprobe_bin,
                        fallback_sr=target_sr or native_sr,
                        fallback_ch=target_ch or native_ch,
                        fallback_dur=est_dur,
                    )
                elif fmt == "wav":
                    tmp_wav = out_dir / f"{stem}_post.wav"
                    try:
                        final_sr, final_ch, final_dur = self._resample_wav_stdlib(
                            out_wav,
                            tmp_wav,
                            target_sr=target_sr,
                            target_channels=target_ch,
                        )
                        tmp_wav.replace(out_wav)
                        final_path = out_wav
                    except Exception:
                        tmp_wav.unlink(missing_ok=True)
                        out_wav.unlink(missing_ok=True)
                        raise

            return {
                "audio_path": str(final_path),
                "duration_s": final_dur,
                "sample_rate": final_sr,
                "channels": final_ch,
                "format": fmt,
                "speed": round(spd, 2),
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

        def _spawn_reaped(cmd: list[str]) -> None:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            def _reap() -> None:
                try:
                    proc.wait()
                except Exception:
                    pass

            threading.Thread(target=_reap, daemon=True, name="play-media-reap").start()

        if sys.platform == "darwin":
            if p.suffix.lower() in (".wav", ".mp3", ".flac", ".m4a", ".aac", ".caf", ".aiff"):
                _spawn_reaped(["afplay", str(p)])
            else:
                _spawn_reaped(["open", str(p)])
        elif sys.platform == "win32":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            _spawn_reaped(["xdg-open", str(p)])
