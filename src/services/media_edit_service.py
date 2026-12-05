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

    def _run(self, cmd: list[str], timeout: Optional[float] = None) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            cmd,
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
                video_streams.append({
                    "index": s.get("index"),
                    "codec": s.get("codec_name"),
                    "width": s.get("width"),
                    "height": s.get("height"),
                    "fps": s.get("r_frame_rate"),
                    "pix_fmt": s.get("pix_fmt"),
                    "bit_rate": s.get("bit_rate"),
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
        proc = subprocess.run(cmd, capture_output=True, creationflags=_creationflags())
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
        has_video = bool(info["video_streams"])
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
                filter_parts.append(f"[0:v]trim=start={st:.3f}:end={en:.3f},setpts=PTS-STARTPTS[v{idx}]")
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

    def trim_video(
        self,
        input_path: Path,
        output_path: Path,
        *,
        start_time: str = "0",
        end_time: str = "",
        lossless: bool = True,
    ) -> Path:
        """截取视频片段（支持无损流拷贝或重新编码）。"""
        src = Path(input_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        cmd = [self._ffmpeg(), "-y"]
        if str(start_time).strip():
            cmd.extend(["-ss", str(start_time).strip()])
        cmd.extend(["-i", str(src)])
        if str(end_time).strip():
            cmd.extend(["-to", str(end_time).strip()])
        if lossless:
            cmd.extend(["-c", "copy", "-avoid_negative_ts", "make_zero"])
        else:
            cmd.extend(["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac"])
        cmd.append(str(out))
        self._run(cmd)
        return out

    def merge_videos(
        self,
        input_paths: list[Path],
        output_path: Path,
        *,
        lossless: bool = True,
    ) -> Path:
        """合并多段视频（无损 concat demuxer 或重编码）。"""
        if len(input_paths) < 2:
            raise ValueError("合并视频至少需要 2 个文件")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        fd, list_name = tempfile.mkstemp(suffix=".txt")
        os.close(fd)
        list_path = Path(list_name)
        try:
            lines = []
            for p in input_paths:
                escaped = str(Path(p).resolve()).replace("'", "'\\''")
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
            ]
            if lossless:
                cmd.extend(["-c", "copy"])
            else:
                cmd.extend(["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac"])
            cmd.append(str(out))
            self._run(cmd)
            return out
        finally:
            list_path.unlink(missing_ok=True)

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
        pattern = out_dir / f"{src.stem}_frame_%04d.{ext}"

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

        info = self.probe_media_info(src)
        total_dur = float(info["duration"] or 0.0)
        start_sec = self._parse_time_seconds(start_time) if start_time.strip() else 0.0
        end_sec = self._parse_time_seconds(end_time) if end_time.strip() else total_dur
        clip_dur = max(0.1, end_sec - start_sec)

        filters: list[str] = []
        if fade_in > 0:
            filters.append(f"afade=t=in:st=0:d={fade_in:.2f}")
        if fade_out > 0 and clip_dur > fade_out:
            filters.append(f"afade=t=out:st={max(0.0, clip_dur - fade_out):.2f}:d={fade_out:.2f}")

        cmd = [self._ffmpeg(), "-y"]
        if start_time.strip():
            cmd.extend(["-ss", start_time.strip()])
        cmd.extend(["-i", str(src)])
        if end_time.strip():
            cmd.extend(["-to", end_time.strip()])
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
            cmd.extend(["-i", str(cover_path), "-map", "0", "-map", "1", "-c", "copy", "-disposition:v:0", "attached_pic"])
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
    def _parse_time_seconds(val: str) -> float:
        text = str(val).strip()
        if not text:
            return 0.0
        parts = text.split(":")
        try:
            if len(parts) == 1:
                return float(parts[0])
            if len(parts) == 2:
                return float(parts[0]) * 60 + float(parts[1])
            if len(parts) == 3:
                return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
        except ValueError:
            pass
        return 0.0
