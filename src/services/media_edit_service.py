# -*- coding: utf-8 -*-
"""零新增依赖音视频编辑服务模块。

基于项目内置 FFmpeg / ffprobe 与 VADService，提供：
- 音视频静音段自动切除（FFmpeg silencedetect / Silero VAD）
- 视频裁剪 / 多段无损或重编码合并
- 视频转 GIF / WebP 动图 / 批量抽帧 / 缩略图预览墙
- 音频裁剪淡入淡出 / 多段拼接 / 音量增益与 EBU R128 响度标准化
- 媒体流详细信息查看（ffprobe）与元数据/封面编辑
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Callable, Optional, TYPE_CHECKING

import numpy as np

from services.ffmpeg_service import _decode_ffmpeg_stderr

if TYPE_CHECKING:
    from services.ffmpeg_service import FFmpegService
    from services.vad_service import VADService


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def compute_speech_segments(
    duration: float,
    silences: list[tuple[float, float]],
    *,
    padding: float = 0.12,
    min_speech: float = 0.2,
) -> list[tuple[float, float]]:
    """根据静音区间列表与总时长计算保留的语音区间（闭区间合并 + 上下文缓冲）。"""
    if duration <= 0:
        return []
    if not silences:
        return [(0.0, duration)]

    sorted_silences = sorted((max(0.0, s), min(duration, e)) for s, e in silences if e > s)
    keep: list[tuple[float, float]] = []
    cursor = 0.0
    for s_start, s_end in sorted_silences:
        if s_start > cursor:
            seg_start = max(0.0, cursor - padding)
            seg_end = min(duration, s_start + padding)
            if seg_end - seg_start >= min_speech:
                keep.append((seg_start, seg_end))
        cursor = max(cursor, s_end)

    if cursor < duration:
        seg_start = max(0.0, cursor - padding)
        seg_end = duration
        if seg_end - seg_start >= min_speech:
            keep.append((seg_start, seg_end))

    if not keep:
        return []

    merged: list[tuple[float, float]] = [keep[0]]
    for st, en in keep[1:]:
        prev_st, prev_en = merged[-1]
        if st <= prev_en + 0.05:
            merged[-1] = (prev_st, max(prev_en, en))
        else:
            merged.append((st, en))
    return merged


class MediaEditService:
    """FFmpeg 音视频高频编辑服务。"""

    def __init__(self, ffmpeg_service: 'FFmpegService') -> None:
        self.ffmpeg_service = ffmpeg_service

    def _ffmpeg(self) -> str:
        path = self.ffmpeg_service.get_ffmpeg_path()
        if not path:
            raise RuntimeError("FFmpeg 不可用，请先安装或配置 FFmpeg")
        return str(path)

    def _run(self, cmd: list[str], timeout: Optional[float] = 600.0) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            creationflags=_creationflags(),
        )
        if proc.returncode != 0:
            err = _decode_ffmpeg_stderr(proc.stderr).strip()
            raise RuntimeError(f"FFmpeg 执行失败: {err[-400:] if err else proc.returncode}")
        return proc

    def probe_media_info(self, input_path: Path) -> dict[str, Any]:
        """使用 ffprobe 获取媒体格式、视频流、音频流、字幕流及元数据。"""
        src = Path(input_path)
        if not src.is_file():
            raise FileNotFoundError(f"媒体文件不存在: {src}")
        info = self.ffmpeg_service.safe_probe(str(src))
        if not info:
            raise RuntimeError("ffprobe 探测失败，请确认文件格式有效且 FFprobe 可用")

        fmt = info.get("format", {}) or {}
        streams = info.get("streams", []) or []
        video_streams = []
        audio_streams = []
        subtitle_streams = []

        for s in streams:
            ctype = s.get("codec_type")
            if ctype == "video":
                disposition = s.get("disposition") or {}
                video_streams.append({
                    "index": s.get("index"),
                    "codec": s.get("codec_name"),
                    "width": s.get("width"),
                    "height": s.get("height"),
                    "fps": s.get("r_frame_rate"),
                    "pix_fmt": s.get("pix_fmt"),
                    "bit_rate": s.get("bit_rate"),
                    "attached_pic": bool(disposition.get("attached_pic", 0)),
                })
            elif ctype == "audio":
                audio_streams.append({
                    "index": s.get("index"),
                    "codec": s.get("codec_name"),
                    "sample_rate": s.get("sample_rate"),
                    "channels": s.get("channels"),
                    "channel_layout": s.get("channel_layout"),
                    "bit_rate": s.get("bit_rate"),
                })
            elif ctype == "subtitle":
                subtitle_streams.append({
                    "index": s.get("index"),
                    "codec": s.get("codec_name"),
                    "language": (s.get("tags") or {}).get("language", ""),
                })

        duration = float(fmt.get("duration") or 0.0)
        bit_rate = int(fmt.get("bit_rate") or 0)
        size = int(fmt.get("size") or src.stat().st_size)

        return {
            "path": str(src),
            "name": src.name,
            "format_name": fmt.get("format_name", ""),
            "format_long_name": fmt.get("format_long_name", ""),
            "duration": round(duration, 3),
            "size_bytes": size,
            "bit_rate": bit_rate,
            "tags": fmt.get("tags", {}) or {},
            "video_streams": video_streams,
            "audio_streams": audio_streams,
            "subtitle_streams": subtitle_streams,
            "raw": info,
        }

    def detect_silence_ffmpeg(
        self,
        input_path: Path,
        *,
        noise_db: float = -35.0,
        min_silence: float = 0.6,
    ) -> tuple[float, list[tuple[float, float]]]:
        """利用 FFmpeg silencedetect 滤镜检测静音段，返回 (总时长, [(start, end), ...])。"""
        info = self.probe_media_info(input_path)
        duration = float(info["duration"])
        ffmpeg = self._ffmpeg()
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-i",
            str(input_path),
            "-af",
            f"silencedetect=noise={noise_db}dB:d={min_silence}",
            "-f",
            "null",
            "-",
        ]
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=300.0,
            creationflags=_creationflags(),
        )
        stderr = _decode_ffmpeg_stderr(proc.stderr)
        if proc.returncode != 0 and "silence_" not in stderr:
            raise RuntimeError(f"静音检测失败: {stderr[-300:]}")

        silences: list[tuple[float, float]] = []
        current_start: Optional[float] = None
        for line in stderr.splitlines():
            m_start = re.search(r"silence_start:\s*([0-9.]+)", line)
            if m_start:
                current_start = float(m_start.group(1))
                continue
            m_end = re.search(r"silence_end:\s*([0-9.]+)", line)
            if m_end:
                end_val = float(m_end.group(1))
                start_val = current_start if current_start is not None else 0.0
                silences.append((start_val, end_val))
                current_start = None
        if current_start is not None and duration > current_start:
            silences.append((current_start, duration))
        return duration, silences

    def detect_speech_vad(
        self,
        input_path: Path,
        vad_service: 'VADService',
        *,
        padding: float = 0.12,
    ) -> tuple[float, list[tuple[float, float]]]:
        """利用已加载的 Silero VAD 模型检测语音区间。"""
        info = self.probe_media_info(input_path)
        duration = float(info["duration"])
        ffmpeg = self._ffmpeg()

        fd, tmp_name = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        tmp_wav = Path(tmp_name)
        try:
            self._run([
                ffmpeg, "-y", "-i", str(input_path),
                "-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le",
                str(tmp_wav),
            ])
            with wave.open(str(tmp_wav), "rb") as wf:
                raw = wf.readframes(wf.getnframes())
            audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            segments = vad_service.detect_speech_segments(audio)
            padded: list[tuple[float, float]] = []
            for st, en in segments:
                pst = max(0.0, st - padding)
                pen = min(duration, en + padding)
                if padded and pst <= padded[-1][1] + 0.05:
                    padded[-1] = (padded[-1][0], max(padded[-1][1], pen))
                else:
                    padded.append((pst, pen))
            return duration, padded
        finally:
            tmp_wav.unlink(missing_ok=True)

    def remove_silence(
        self,
        input_path: Path,
        output_path: Path,
        *,
        mode: str = "ffmpeg",
        noise_db: float = -35.0,
        min_silence: float = 0.6,
        padding: float = 0.12,
        vad_service: Optional['VADService'] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        """自动切除静音片段并拼接保留的人声/有效段落。"""
        src = Path(input_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        info = self.probe_media_info(src)
        non_cover_videos = [s for s in info["video_streams"] if not s.get("attached_pic")]
        has_video = bool(non_cover_videos)
        video_spec = f"0:{non_cover_videos[0]['index']}" if (has_video and non_cover_videos[0].get("index") is not None) else "0:v:0"
        has_audio = bool(info["audio_streams"])
        if not has_audio:
            raise ValueError("输入文件不包含音频流，无法检测静音")

        if progress_callback:
            progress_callback(0.2, "正在分析静音片段...")

        if mode == "vad":
            if vad_service is None or vad_service.vad is None:
                raise RuntimeError("VAD 模型未加载")
            duration, segments = self.detect_speech_vad(src, vad_service, padding=padding)
        else:
            duration, silences = self.detect_silence_ffmpeg(src, noise_db=noise_db, min_silence=min_silence)
            segments = compute_speech_segments(duration, silences, padding=padding)

        if not segments:
            raise RuntimeError("未检测到有效语音片段（可尝试调低静音阈值）")

        kept_duration = sum(e - s for s, e in segments)
        if progress_callback:
            progress_callback(0.55, f"保留 {len(segments)} 段（共 {kept_duration:.1f}s），正在拼接导出...")

        filter_parts: list[str] = []
        concat_inputs: list[str] = []
        for idx, (st, en) in enumerate(segments):
            if has_video:
                filter_parts.append(f"[{video_spec}]trim=start={st:.3f}:end={en:.3f},setpts=PTS-STARTPTS[v{idx}]")
                filter_parts.append(f"[0:a]atrim=start={st:.3f}:end={en:.3f},asetpts=PTS-STARTPTS[a{idx}]")
                concat_inputs.append(f"[v{idx}][a{idx}]")
            else:
                filter_parts.append(f"[0:a]atrim=start={st:.3f}:end={en:.3f},asetpts=PTS-STARTPTS[a{idx}]")
                concat_inputs.append(f"[a{idx}]")

        if has_video:
            filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(segments)}:v=1:a=1[outv][outa]")
            map_args = ["-map", "[outv]", "-map", "[outa]"]
        else:
            filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(segments)}:v=0:a=1[outa]")
            map_args = ["-map", "[outa]"]

        filter_graph = ";\n".join(filter_parts)
        if len(filter_graph) <= 8000:
            cmd = [
                self._ffmpeg(),
                "-y",
                "-i",
                str(src),
                "-filter_complex",
                filter_graph,
                *map_args,
                str(out),
            ]
            self._run(cmd)
        else:
            # 超长滤镜图优先使用 FFmpeg 7/8 标准 `-/filter_complex`，旧版回退 `-filter_complex_script`
            fd, script_name = tempfile.mkstemp(suffix=".txt")
            os.close(fd)
            script_path = Path(script_name)
            try:
                script_path.write_text(filter_graph, encoding="utf-8")
                cmd_new = [
                    self._ffmpeg(),
                    "-y",
                    "-i",
                    str(src),
                    "-/filter_complex",
                    str(script_path),
                    *map_args,
                    str(out),
                ]
                try:
                    self._run(cmd_new)
                except RuntimeError:
                    cmd_legacy = [
                        self._ffmpeg(),
                        "-y",
                        "-i",
                        str(src),
                        "-filter_complex_script",
                        str(script_path),
                        *map_args,
                        str(out),
                    ]
                    self._run(cmd_legacy)
            finally:
                script_path.unlink(missing_ok=True)

        if progress_callback:
            progress_callback(1.0, "静音切除完成")

        return {
            "output_path": str(out),
            "original_duration": round(duration, 2),
            "kept_duration": round(kept_duration, 2),
            "removed_duration": round(max(0.0, duration - kept_duration), 2),
            "segment_count": len(segments),
        }

    def _probe_prev_keyframe_time(self, input_path: Path, target_sec: float) -> Optional[float]:
        """探测 target_sec 之前（含 +0.05s 容差内）最近的关键帧时间戳（秒）；无法探测时返回 None。"""
        if target_sec <= 0.05:
            return 0.0
        ffprobe_fn = getattr(self.ffmpeg_service, "get_ffprobe_path", None)
        ffprobe = ffprobe_fn() if callable(ffprobe_fn) else None
        if not ffprobe:
            return None
        win_start = max(0.0, target_sec - 20.0)
        win_end = target_sec + 0.5
        cmd = [
            str(ffprobe),
            "-v",
            "error",
            "-print_format",
            "json",
            "-select_streams",
            "v:0",
            "-skip_frame",
            "nokey",
            "-read_intervals",
            f"{win_start:.3f}%{win_end:.3f}",
            "-show_entries",
            "frame=best_effort_timestamp_time,pts_time,pkt_dts_time",
            str(input_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=6.0,
                creationflags=_creationflags(),
            )
            if proc.returncode != 0 or not getattr(proc, "stdout", None):
                return None
            import json as _json

            payload = _json.loads(proc.stdout.decode("utf-8", errors="replace"))
            frames = payload.get("frames")
            if not isinstance(frames, list):
                return None
            cands: list[float] = []
            for f in frames:
                raw_ts = (
                    f.get("best_effort_timestamp_time")
                    if f.get("best_effort_timestamp_time") is not None
                    else (f.get("pts_time") if f.get("pts_time") is not None else f.get("pkt_dts_time"))
                )
                if raw_ts is None:
                    continue
                try:
                    ts = float(raw_ts)
                except (TypeError, ValueError):
                    continue
                if ts <= target_sec + 0.05:
                    cands.append(max(0.0, ts))
            if cands:
                return max(cands)
            return 0.0 if win_start == 0.0 else None
        except Exception:
            return None

    @staticmethod
    def _video_reencode_args(
        output_path: Path,
        *,
        has_video: bool = True,
        has_audio: bool = True,
        odd_dims: bool = False,
    ) -> list[str]:
        """根据目标容器扩展名生成高画质帧级精准重编码参数。"""
        ext = output_path.suffix.lower()
        args: list[str] = []
        if has_video:
            if odd_dims and ext != ".webm":
                args.extend(["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"])
            if ext == ".webm":
                args.extend(["-c:v", "libvpx-vp9", "-crf", "28", "-b:v", "0", "-deadline", "good", "-cpu-used", "4"])
            else:
                args.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"])
                if ext in {".mp4", ".mov", ".m4v"}:
                    args.extend(["-movflags", "+faststart"])
        else:
            args.append("-vn")

        if has_audio:
            if ext == ".webm":
                args.extend(["-c:a", "libopus", "-b:a", "128k"])
            elif ext == ".avi":
                args.extend(["-c:a", "aac", "-b:a", "192k"])
            else:
                args.extend(["-c:a", "aac", "-b:a", "192k"])
        else:
            args.append("-an")
        return args

    def _resolve_trim_bounds(
        self,
        src: Path,
        start_time: str,
        end_time: str,
    ) -> tuple[float, Optional[float], float, dict[str, Any]]:
        """解析并校验截取起止时间（秒），同时返回媒体探测元数据。"""
        if not src.is_file():
            raise FileNotFoundError(f"媒体文件不存在: {src}")
        try:
            info = self.probe_media_info(src)
        except Exception:
            info = {"duration": 0.0, "video_streams": [{"width": 0, "height": 0}], "audio_streams": [{}]}

        total_dur = float(info.get("duration") or 0.0)
        s_raw = str(start_time or "").strip()
        e_raw = str(end_time or "").strip()
        start_sec = self._parse_time_seconds(s_raw, strict=True) if s_raw else 0.0
        end_sec: Optional[float] = self._parse_time_seconds(e_raw, strict=True) if e_raw else None

        if total_dur > 0 and start_sec >= total_dur - 1e-3:
            raise ValueError(f"开始时间 ({start_sec:.2f}s) 不能大于或等于媒体总时长 ({total_dur:.2f}s)")
        if end_sec is not None:
            if end_sec <= start_sec + 1e-3:
                raise ValueError(f"结束时间 ({end_sec:.2f}s) 必须大于开始时间 ({start_sec:.2f}s)")
            if total_dur > 0 and end_sec > total_dur:
                end_sec = total_dur
        return start_sec, end_sec, total_dur, info

    def trim_video(
        self,
        input_path: Path,
        output_path: Path,
        *,
        start_time: str = "0",
        end_time: str = "",
        lossless: bool = False,
        cut_mode: Optional[str] = None,
    ) -> Path:
        """截取视频片段。

        关键修复：
        1. 严禁将 ``-ss`` 放在 ``-i`` 之前而将 ``-to`` 放在 ``-i`` 之后（输入侧 ``-ss`` 会把时间戳归零，
           导致输出侧 ``-to`` 被当作持续时长 ``-t``，无法在指定结束时间截断）。
           现在统一在输入侧配对 ``-ss <start> -to <end> -i <src>``（或精确输出时长 ``-t <dur>``）。
        2. 支持三种截取精度模式（``cut_mode``）：
           - ``"accurate"``：帧级精准重编码截取（默认，毫秒级对齐任意非关键帧起止点）；
           - ``"smart"``：智能截取——当起点恰好位于关键帧（±0.15s，如从 0 秒起截）时走极速无损流拷贝，
             当起点处于两个关键帧中间时自动切换高画质精准重编码，杜绝回退到上一个关键帧导致“没截掉开头”；
           - ``"keyframe"``：强制关键帧无损流拷贝（``-c copy``，不重编码，起点按前序关键帧对齐）。
        """
        src = Path(input_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        start_sec, end_sec, _total_dur, info = self._resolve_trim_bounds(src, start_time, end_time)
        v_streams = info.get("video_streams") or []
        a_streams = info.get("audio_streams") or []
        has_video = bool(v_streams)
        has_audio = bool(a_streams)
        w0 = int((v_streams[0].get("width") or 0)) if v_streams else 0
        h0 = int((v_streams[0].get("height") or 0)) if v_streams else 0
        odd_dims = (w0 > 0 and w0 % 2 == 1) or (h0 > 0 and h0 % 2 == 1)

        eff_mode = (cut_mode or "").strip().lower()
        if eff_mode not in {"accurate", "smart", "keyframe"}:
            eff_mode = "smart" if lossless else "accurate"

        use_stream_copy = False
        if eff_mode == "keyframe":
            use_stream_copy = True
        elif eff_mode == "smart":
            if start_sec <= 0.05:
                use_stream_copy = True
            else:
                prev_kf = self._probe_prev_keyframe_time(src, start_sec)
                if prev_kf is None:
                    # 当运行在无 ffprobe 的纯 mock 测试环境且调用方显式传了 lossless=True 时保留 copy 行为；
                    # 真实文件下 ffprobe 会返回实际前序关键帧秒数，若偏离超过 0.15s 则自动走精准重编码。
                    use_stream_copy = bool(lossless and cut_mode is None)
                elif abs(start_sec - prev_kf) <= 0.15:
                    use_stream_copy = True
                    start_sec = prev_kf

        cmd = [self._ffmpeg(), "-y"]
        if start_sec > 0 or str(start_time).strip():
            cmd.extend(["-ss", f"{start_sec:.6f}".rstrip("0").rstrip(".")])
        if end_sec is not None:
            cmd.extend(["-to", f"{end_sec:.6f}".rstrip("0").rstrip(".")])
        cmd.extend(["-i", str(src)])

        if use_stream_copy:
            cmd.extend(["-c", "copy", "-avoid_negative_ts", "make_zero"])
        else:
            cmd.extend(
                self._video_reencode_args(
                    out,
                    has_video=has_video,
                    has_audio=has_audio,
                    odd_dims=odd_dims,
                )
            )
        cmd.append(str(out))
        self._run(cmd)
        return out

    def cut_out_video_segment(
        self,
        input_path: Path,
        output_path: Path,
        *,
        start_time: str,
        end_time: str,
        cut_mode: str = "accurate",
    ) -> Path:
        """剔除视频中间指定区间 [start_time, end_time]，并将保留的头尾片段无缝拼接导出。"""
        src = Path(input_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        if not str(end_time or "").strip():
            raise ValueError("剔除片段模式需要填写要删掉的结束时间（若只需删掉末尾，请使用「视频片段截取」保留前半段）")

        start_sec, end_sec, total_dur, info = self._resolve_trim_bounds(src, start_time, end_time)
        assert end_sec is not None
        if total_dur <= 0:
            raise RuntimeError("无法获取视频总时长，请检查视频文件或 FFprobe 是否可用")

        keep_head = start_sec > 0.05
        keep_tail = end_sec < total_dur - 0.05
        if not keep_head and not keep_tail:
            raise ValueError("剔除区间覆盖了整段视频，没有可保留的画面")
        if not keep_head:
            return self.trim_video(src, out, start_time=f"{end_sec:.3f}", end_time="", cut_mode=cut_mode)
        if not keep_tail:
            return self.trim_video(src, out, start_time="0", end_time=f"{start_sec:.3f}", cut_mode=cut_mode)

        return self._concat_subranges_single_input(
            src,
            out,
            [(0.0, start_sec), (end_sec, total_dur)],
            info=info,
        )

    @classmethod
    def parse_time_ranges(cls, ranges_text: str, total_duration: float = 0.0) -> list[tuple[float, float]]:
        """解析多段区间文本（每行或分号分隔，如 ``00:05 - 00:15``、``20 ~ 35.5``、``01:00 - end``）。"""
        raw = str(ranges_text or "").strip()
        if not raw:
            raise ValueError("请输入至少一段截取时间区间（例如：00:05 - 00:15）")

        chunks = [ln.strip() for ln in re.split(r"[\r\n;；]+", raw) if ln.strip()]
        parsed: list[tuple[float, float]] = []
        for idx, line in enumerate(chunks, start=1):
            m = re.match(r"^\s*([^\-~～—–>→,，]+?)\s*(?:[\-~～—–,，]+|->|→|至|到)\s*(.*?)\s*$", line)
            if not m:
                raise ValueError(f"第 {idx} 段区间格式无效: {line!r}（示例：00:05 - 00:15）")
            s_tok, e_tok = m.group(1).strip(), m.group(2).strip()
            st = cls._parse_time_seconds(s_tok, strict=True) if s_tok else 0.0
            if not e_tok or e_tok.lower() in {"end", "eof", "结尾", "末尾"}:
                if total_duration <= 0:
                    raise ValueError(f"第 {idx} 段区间未指定结束时间，且无法探测视频总时长")
                en = total_duration
            else:
                en = cls._parse_time_seconds(e_tok, strict=True)

            if total_duration > 0:
                if st >= total_duration - 1e-3:
                    raise ValueError(f"第 {idx} 段开始时间 ({st:.2f}s) 已超过视频总时长 ({total_duration:.2f}s)")
                en = min(en, total_duration)
            if en <= st + 1e-3:
                raise ValueError(f"第 {idx} 段结束时间 ({en:.2f}s) 必须大于开始时间 ({st:.2f}s)")
            parsed.append((st, en))
        return parsed

    def _concat_subranges_single_input(
        self,
        src: Path,
        out: Path,
        segments: list[tuple[float, float]],
        *,
        info: Optional[dict[str, Any]] = None,
    ) -> Path:
        """单次解码对同一视频的多个时间区间执行帧级精准 trim/atrim 并无缝拼接。"""
        media_info = info or self.probe_media_info(src)
        v_streams = media_info.get("video_streams") or []
        a_streams = media_info.get("audio_streams") or []
        has_video = bool(v_streams)
        has_audio = bool(a_streams)
        w0 = int((v_streams[0].get("width") or 0)) if v_streams else 0
        h0 = int((v_streams[0].get("height") or 0)) if v_streams else 0
        odd_dims = (w0 > 0 and w0 % 2 == 1) or (h0 > 0 and h0 % 2 == 1)

        filter_parts: list[str] = []
        concat_inputs: list[str] = []
        for idx, (st, en) in enumerate(segments):
            if has_video:
                even_fix = ",scale=trunc(iw/2)*2:trunc(ih/2)*2" if (odd_dims and out.suffix.lower() != ".webm") else ""
                filter_parts.append(f"[0:v:0]trim=start={st:.4f}:end={en:.4f},setpts=PTS-STARTPTS{even_fix}[v{idx}]")
            if has_audio:
                filter_parts.append(f"[0:a:0]atrim=start={st:.4f}:end={en:.4f},asetpts=PTS-STARTPTS[a{idx}]")
            if has_video and has_audio:
                concat_inputs.append(f"[v{idx}][a{idx}]")
            elif has_video:
                concat_inputs.append(f"[v{idx}]")
            else:
                concat_inputs.append(f"[a{idx}]")

        if has_video and has_audio:
            filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(segments)}:v=1:a=1[outv][outa]")
            map_args = ["-map", "[outv]", "-map", "[outa]"]
        elif has_video:
            filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(segments)}:v=1:a=0[outv]")
            map_args = ["-map", "[outv]"]
        else:
            filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(segments)}:v=0:a=1[outa]")
            map_args = ["-map", "[outa]"]

        enc_args = [
            x
            for x in self._video_reencode_args(out, has_video=has_video, has_audio=has_audio, odd_dims=False)
            if x not in {"-vn", "-an"}
        ]
        cmd = [
            self._ffmpeg(),
            "-y",
            "-i",
            str(src),
            "-filter_complex",
            ";".join(filter_parts),
            *map_args,
            *enc_args,
            str(out),
        ]
        self._run(cmd)
        return out

    def extract_video_segments(
        self,
        input_path: Path,
        output_target: Path,
        *,
        ranges_text: str,
        merge_segments: bool = False,
        cut_mode: str = "accurate",
    ) -> list[Path]:
        """从单个视频中截取多段时间区间，支持分别导出为多个独立文件或合并为一个集锦视频。"""
        src = Path(input_path)
        if not src.is_file():
            raise FileNotFoundError(f"视频文件不存在: {src}")
        info = self.probe_media_info(src)
        total_dur = float(info.get("duration") or 0.0)
        segments = self.parse_time_ranges(ranges_text, total_duration=total_dur)

        if merge_segments:
            out_file = Path(output_target)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            if len(segments) == 1:
                st, en = segments[0]
                return [self.trim_video(src, out_file, start_time=f"{st:.3f}", end_time=f"{en:.3f}", cut_mode=cut_mode)]
            return [self._concat_subranges_single_input(src, out_file, segments, info=info)]

        out_dir = Path(output_target)
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = src.suffix or ".mp4"
        outputs: list[Path] = []
        for idx, (st, en) in enumerate(segments, start=1):
            dst = out_dir / f"{src.stem}_clip{idx:02d}_{int(st)}s-{int(round(en))}s{ext}"
            k = 1
            while dst.exists():
                dst = out_dir / f"{src.stem}_clip{idx:02d}_{int(st)}s-{int(round(en))}s_{k}{ext}"
                k += 1
            self.trim_video(src, dst, start_time=f"{st:.4f}", end_time=f"{en:.4f}", cut_mode=cut_mode)
            outputs.append(dst)
        return outputs

    def merge_videos(
        self,
        input_paths: list[Path],
        output_path: Path,
        *,
        lossless: bool = True,
    ) -> Path:
        """合并多段视频（同规格支持极速无损 concat demuxer；异构分辨率/编码/有无音轨自动归一化 filter_complex 合并）。"""
        if len(input_paths) < 2:
            raise ValueError("合并视频至少需要 2 个文件")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        resolved_inputs = [Path(p).resolve() for p in input_paths]

        probed_list: list[dict[str, Any]] = []
        can_stream_copy = bool(lossless)
        for p in resolved_inputs:
            if not p.is_file():
                raise FileNotFoundError(f"待合并视频不存在: {p}")
            try:
                probed_list.append(self.probe_media_info(p))
            except Exception:
                probed_list = []
                break

        if can_stream_copy and len(probed_list) == len(resolved_inputs):
            def _sig(inf: dict[str, Any]) -> tuple:
                vs = inf.get("video_streams") or []
                as_ = inf.get("audio_streams") or []
                v0 = vs[0] if vs else {}
                a0 = as_[0] if as_ else {}
                return (
                    v0.get("codec"),
                    v0.get("width"),
                    v0.get("height"),
                    v0.get("pix_fmt"),
                    bool(as_),
                    a0.get("codec"),
                    a0.get("sample_rate"),
                    a0.get("channels"),
                )

            first_sig = _sig(probed_list[0])
            if any(_sig(x) != first_sig for x in probed_list[1:]):
                # 各段视频编码/分辨率/音轨规格不一致时，concat demuxer -c copy 会导致后半段花屏、卡死或静音，自动切换安全重编码合并
                can_stream_copy = False

        if can_stream_copy:
            fd, list_name = tempfile.mkstemp(suffix=".txt")
            os.close(fd)
            list_path = Path(list_name)
            try:
                lines = []
                for p in resolved_inputs:
                    escaped = str(p).replace("'", "'\\''")
                    lines.append(f"file '{escaped}'")
                list_path.write_text("\n".join(lines), encoding="utf-8")

                cmd = [
                    self._ffmpeg(),
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_path),
                    "-c",
                    "copy",
                    str(out),
                ]
                self._run(cmd)
                return out
            finally:
                list_path.unlink(missing_ok=True)

        # 重编码合并：使用 filter_complex 统一分辨率、像素格式、帧率与音频采样率（无音轨素材自动补静音轨）
        first_vs = (probed_list[0].get("video_streams") or [{}])[0] if probed_list else {}
        target_w = int(first_vs.get("width") or 1280)
        target_h = int(first_vs.get("height") or 720)
        target_w = max(2, (target_w // 2) * 2)
        target_h = max(2, (target_h // 2) * 2)
        any_audio = any(bool(inf.get("audio_streams")) for inf in probed_list) if probed_list else True

        cmd = [self._ffmpeg(), "-y"]
        for p in resolved_inputs:
            cmd.extend(["-i", str(p)])

        filter_parts: list[str] = []
        concat_ins: list[str] = []
        for idx, p in enumerate(resolved_inputs):
            inf = probed_list[idx] if idx < len(probed_list) else {}
            filter_parts.append(
                f"[{idx}:v:0]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{idx}]"
            )
            if any_audio:
                if not probed_list or bool(inf.get("audio_streams")):
                    filter_parts.append(
                        f"[{idx}:a:0]aformat=sample_rates=44100:channel_layouts=stereo,asetpts=PTS-STARTPTS[a{idx}]"
                    )
                else:
                    dur = max(0.1, float(inf.get("duration") or 1.0))
                    filter_parts.append(
                        f"anullsrc=channel_layout=stereo:sample_rate=44100,atrim=0:{dur:.4f},asetpts=PTS-STARTPTS[a{idx}]"
                    )
                concat_ins.append(f"[v{idx}][a{idx}]")
            else:
                concat_ins.append(f"[v{idx}]")

        if any_audio:
            filter_parts.append(f"{''.join(concat_ins)}concat=n={len(resolved_inputs)}:v=1:a=1[outv][outa]")
            map_args = ["-map", "[outv]", "-map", "[outa]"]
        else:
            filter_parts.append(f"{''.join(concat_ins)}concat=n={len(resolved_inputs)}:v=1:a=0[outv]")
            map_args = ["-map", "[outv]"]

        enc_args = [
            x
            for x in self._video_reencode_args(out, has_video=True, has_audio=any_audio, odd_dims=False)
            if x not in {"-vn", "-an"}
        ]
        cmd.extend(["-filter_complex", ";".join(filter_parts), *map_args, *enc_args, str(out)])
        self._run(cmd)
        return out

    def video_to_gif(
        self,
        input_path: Path,
        output_path: Path,
        *,
        fps: int = 12,
        width: int = 480,
        start_time: str = "",
        duration: str = "",
    ) -> Path:
        """使用两遍调色板 (palettegen + paletteuse) 将视频转为高质量 GIF。"""
        src = Path(input_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        scale_expr = f"scale={width}:-1:flags=lanczos" if width > 0 else "null"
        vf_base = f"fps={max(1, fps)},{scale_expr}"
        vf = f"{vf_base},split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"

        cmd = [self._ffmpeg(), "-y"]
        if start_time.strip():
            cmd.extend(["-ss", start_time.strip()])
        if duration.strip():
            cmd.extend(["-t", duration.strip()])
        cmd.extend(["-i", str(src), "-vf", vf, "-loop", "0", str(out)])
        self._run(cmd)
        return out

    def video_to_webp(
        self,
        input_path: Path,
        output_path: Path,
        *,
        fps: int = 12,
        width: int = 480,
        quality: int = 75,
        loop: int = 0,
        start_time: str = "",
        duration: str = "",
    ) -> Path:
        """将视频转换为 WebP 动图。"""
        src = Path(input_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        scale_expr = f"scale={width}:-1:flags=lanczos" if width > 0 else "null"
        vf = f"fps={max(1, fps)},{scale_expr}"

        cmd = [self._ffmpeg(), "-y"]
        if start_time.strip():
            cmd.extend(["-ss", start_time.strip()])
        if duration.strip():
            cmd.extend(["-t", duration.strip()])
        cmd.extend([
            "-i", str(src),
            "-vf", vf,
            "-vcodec", "libwebp",
            "-lossless", "0",
            "-q:v", str(max(1, min(100, quality))),
            "-loop", str(loop),
            "-an",
            str(out),
        ])
        try:
            self._run(cmd)
        except RuntimeError as exc:
            # 部分 FFmpeg 发行版未内置 libwebp 编码器，自动回退到 FFmpeg 抽帧 + Pillow 原生动态 WebP
            if "libwebp" not in str(exc).lower() and "encoder" not in str(exc).lower():
                raise
            from PIL import Image

            with tempfile.TemporaryDirectory() as tmp_frames:
                frame_pat = str(Path(tmp_frames) / "frame_%05d.png")
                fb_cmd = [self._ffmpeg(), "-y"]
                if start_time.strip():
                    fb_cmd.extend(["-ss", start_time.strip()])
                if duration.strip():
                    fb_cmd.extend(["-t", duration.strip()])
                fb_cmd.extend(["-i", str(src), "-vf", vf, "-an", frame_pat])
                self._run(fb_cmd)
                frame_files = sorted(Path(tmp_frames).glob("frame_*.png"))
                if not frame_files:
                    raise RuntimeError("未能从视频提取有效帧以生成 WebP")
                imgs = [Image.open(fp).convert("RGBA") for fp in frame_files]
                try:
                    frame_ms = max(20, int(round(1000.0 / max(1, fps))))
                    imgs[0].save(
                        out,
                        format="WEBP",
                        save_all=True,
                        append_images=imgs[1:],
                        duration=frame_ms,
                        loop=int(loop),
                        quality=max(1, min(100, quality)),
                    )
                finally:
                    for im in imgs:
                        im.close()
        return out

    def extract_frames(
        self,
        input_path: Path,
        output_dir: Path,
        *,
        fps: float = 1.0,
        img_format: str = "png",
        max_frames: int = 0,
    ) -> list[Path]:
        """按指定帧率批量抽帧保存为图片。"""
        src = Path(input_path)
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = img_format.lower().lstrip(".") or "png"
        safe_stem = src.stem.replace("%", "%%")
        pattern = out_dir / f"{safe_stem}_frame_%04d.{ext}"

        cmd = [
            self._ffmpeg(), "-y", "-i", str(src),
            "-vf", f"fps={max(0.05, float(fps))}",
        ]
        if max_frames > 0:
            cmd.extend(["-frames:v", str(max_frames)])
        cmd.append(str(pattern))
        self._run(cmd)
        return sorted(out_dir.glob(f"{src.stem}_frame_*.{ext}"))

    def create_thumbnail_grid(
        self,
        input_path: Path,
        output_path: Path,
        *,
        cols: int = 4,
        rows: int = 4,
        tile_width: int = 320,
    ) -> Path:
        """生成视频均匀抽帧缩略图预览墙（contact sheet）。"""
        info = self.probe_media_info(input_path)
        duration = max(1.0, float(info["duration"] or 1.0))
        total_tiles = max(1, cols * rows)
        sample_fps = total_tiles / duration
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        vf = f"fps={sample_fps:.6f},scale={tile_width}:-1,tile={cols}x{rows}"
        cmd = [
            self._ffmpeg(), "-y", "-i", str(input_path),
            "-frames:v", "1",
            "-vf", vf,
            str(out),
        ]
        self._run(cmd)
        return out

    def trim_audio(
        self,
        input_path: Path,
        output_path: Path,
        *,
        start_time: str = "0",
        end_time: str = "",
        fade_in: float = 0.0,
        fade_out: float = 0.0,
    ) -> Path:
        """音频裁剪与淡入淡出。"""
        src = Path(input_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        start_sec, end_sec, total_dur, _info = self._resolve_trim_bounds(src, start_time, end_time)
        eff_end = end_sec if end_sec is not None else total_dur
        clip_dur = max(0.1, eff_end - start_sec) if eff_end > start_sec else 0.0

        filters: list[str] = []
        if fade_in > 0:
            filters.append(f"afade=t=in:st=0:d={fade_in:.2f}")
        if fade_out > 0 and clip_dur > fade_out:
            filters.append(f"afade=t=out:st={max(0.0, clip_dur - fade_out):.2f}:d={fade_out:.2f}")

        cmd = [self._ffmpeg(), "-y"]
        if start_sec > 0 or str(start_time).strip():
            cmd.extend(["-ss", f"{start_sec:.6f}".rstrip("0").rstrip(".")])
        if end_sec is not None:
            cmd.extend(["-to", f"{end_sec:.6f}".rstrip("0").rstrip(".")])
        cmd.extend(["-i", str(src)])
        if filters:
            cmd.extend(["-af", ",".join(filters)])
        elif src.suffix.lower() == out.suffix.lower():
            cmd.extend(["-c", "copy"])
        cmd.append(str(out))
        self._run(cmd)
        return out

    def concat_audio(self, input_paths: list[Path], output_path: Path) -> Path:
        """拼接多个音频文件。"""
        if len(input_paths) < 2:
            raise ValueError("拼接音频至少需要 2 个文件")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = [self._ffmpeg(), "-y"]
        inputs = []
        for idx, p in enumerate(input_paths):
            cmd.extend(["-i", str(p)])
            inputs.append(f"[{idx}:a]")
        cmd.extend([
            "-filter_complex",
            f"{''.join(inputs)}concat=n={len(input_paths)}:v=0:a=1[outa]",
            "-map", "[outa]",
            str(out),
        ])
        self._run(cmd)
        return out

    def normalize_audio(
        self,
        input_path: Path,
        output_path: Path,
        *,
        mode: str = "loudnorm",
        target_lufs: float = -16.0,
        gain_db: float = 0.0,
    ) -> Path:
        """音频音量增益或 EBU R128 响度标准化。"""
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        if mode == "gain":
            af = f"volume={gain_db:+.2f}dB"
        else:
            af = f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11"
        cmd = [self._ffmpeg(), "-y", "-i", str(input_path), "-af", af, str(out)]
        self._run(cmd)
        return out

    def update_media_metadata(
        self,
        input_path: Path,
        output_path: Path,
        metadata: dict[str, str],
        cover_path: Optional[Path] = None,
    ) -> Path:
        """无损更新音频/视频元数据标签及可选封面图片。"""
        src = Path(input_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        cmd = [self._ffmpeg(), "-y", "-i", str(src)]
        if cover_path is not None and Path(cover_path).is_file():
            try:
                n_v = len(self.probe_media_info(src).get("video_streams") or [])
            except Exception:
                n_v = 0
            cmd.extend([
                "-i", str(cover_path),
                "-map", "0",
                "-map", "1",
                "-c", "copy",
                f"-disposition:v:{n_v}", "attached_pic",
            ])
        else:
            cmd.extend(["-map", "0", "-c", "copy"])

        for k, v in (metadata or {}).items():
            key = str(k).strip()
            if key:
                cmd.extend(["-metadata", f"{key}={v}"])
        cmd.append(str(out))
        self._run(cmd)
        return out

    @staticmethod
    def _parse_time_seconds(val: str, *, strict: bool = False) -> float:
        text = str(val).strip().replace("：", ":")
        if text.lower().endswith(("s", "秒")):
            text = text[:-1].strip()
        if not text:
            return 0.0
        parts = text.split(":")
        try:
            if len(parts) == 1:
                sec = float(parts[0])
            elif len(parts) == 2:
                sec = int(parts[0]) * 60 + float(parts[1])
            elif len(parts) == 3:
                sec = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
            else:
                raise ValueError("too many colons")
            if sec < 0 or not np.isfinite(sec):
                raise ValueError("negative or non-finite time")
            return sec
        except ValueError as exc:
            if strict:
                raise ValueError(f"时间格式无效: {val!r}（支持秒数如 5.5 或时分秒如 00:01:30）") from exc
            return 0.0
