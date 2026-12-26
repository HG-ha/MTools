# -*- coding: utf-8 -*-
"""零依赖进阶媒体服务：字幕时间轴/双语工具箱、视频去黑边翻转、视频 BGM 混音、音频降噪/声道/波形图。"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Optional

from services.ffmpeg_service import FFmpegService
from utils.subtitle_utils import (
    parse_subtitle_file,
    segments_to_ass,
    segments_to_lrc,
    segments_to_srt,
    segments_to_txt,
    segments_to_vtt,
)


class MediaProService:
    """基于现有 FFmpeg 与 subtitle_utils 的音视频/字幕进阶处理服务。"""

    def __init__(self, ffmpeg_service: Optional[FFmpegService] = None) -> None:
        self.ffmpeg_service = ffmpeg_service or FFmpegService()

    def _ffmpeg(self) -> str:
        exe = self.ffmpeg_service.get_ffmpeg_path()
        if not exe:
            raise RuntimeError("未找到可用的 FFmpeg，请先安装或配置 FFmpeg")
        return exe

    def _run_ffmpeg(self, args: list[str], timeout: Optional[float] = 600.0) -> str:
        cmd = [self._ffmpeg(), "-y", *args]
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip()[-600:] or f"FFmpeg 执行失败 (code={proc.returncode})")
        return proc.stderr

    # ==================== 1. 字幕工具箱（偏移/双语合并/标签清理） ====================

    @classmethod
    def _write_segments(cls, segments: list[dict[str, Any]], output_path: Path, fmt: str) -> Path:
        out = Path(output_path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        f = (fmt or out.suffix.lstrip(".") or "srt").strip().lower()
        if f == "vtt":
            content = segments_to_vtt(segments)
        elif f == "ass":
            content = segments_to_ass(segments)
        elif f == "lrc":
            content = segments_to_lrc(segments)
        elif f == "txt":
            content = segments_to_txt(segments)
        else:
            content = segments_to_srt(segments)
        out.write_text(content, encoding="utf-8")
        return out

    @classmethod
    def shift_subtitle(
        cls,
        input_path: Path,
        output_path: Path,
        offset_seconds: float,
        target_format: str = "",
    ) -> dict[str, Any]:
        """整体平移字幕时间轴（正值延后，负值提前，自动钳制 >= 0）。"""
        src = Path(input_path).expanduser().resolve()
        segs, _, _ = parse_subtitle_file(str(src))
        shifted: list[dict[str, Any]] = []
        delta = float(offset_seconds)
        for seg in segs:
            st = max(0.0, float(seg.get("start", 0.0)) + delta)
            ed = max(st + 0.05, float(seg.get("end", st + 1.0)) + delta)
            shifted.append({**seg, "start": st, "end": ed})
        out = cls._write_segments(shifted, output_path, target_format or src.suffix.lstrip("."))
        return {"output_path": str(out), "count": len(shifted), "offset_seconds": delta}

    @classmethod
    def clean_subtitle(
        cls,
        input_path: Path,
        output_path: Path,
        strip_tags: bool = True,
        remove_empty: bool = True,
        target_format: str = "",
    ) -> dict[str, Any]:
        """清理 HTML/ASS 样式标签与空字幕条并重新编号导出。"""
        src = Path(input_path).expanduser().resolve()
        segs, _, _ = parse_subtitle_file(str(src))
        cleaned: list[dict[str, Any]] = []
        for seg in segs:
            txt = str(seg.get("text", ""))
            if strip_tags:
                txt = re.sub(r"<[^>]+>", "", txt)
                txt = re.sub(r"\{\\[^}]*\}", "", txt)
            txt = "\n".join(ln.strip() for ln in txt.splitlines() if ln.strip()).strip()
            if remove_empty and not txt:
                continue
            cleaned.append({**seg, "text": txt})
        out = cls._write_segments(cleaned, output_path, target_format or src.suffix.lstrip("."))
        return {"output_path": str(out), "original_count": len(segs), "cleaned_count": len(cleaned)}

    @classmethod
    def merge_bilingual_subtitles(
        cls,
        primary_path: Path,
        secondary_path: Path,
        output_path: Path,
        target_format: str = "srt",
        tolerance: float = 1.5,
    ) -> dict[str, Any]:
        """按时间轴临近匹配将两条单语字幕合并为双语字幕。"""
        p_segs, _, _ = parse_subtitle_file(str(Path(primary_path).expanduser().resolve()))
        s_segs, _, _ = parse_subtitle_file(str(Path(secondary_path).expanduser().resolve()))
        tol = max(0.1, float(tolerance))
        merged: list[dict[str, Any]] = []
        matched = 0
        for p in p_segs:
            p_mid = (float(p["start"]) + float(p["end"])) * 0.5
            best: Optional[dict[str, Any]] = None
            best_dist = tol + 1.0
            for s in s_segs:
                s_mid = (float(s["start"]) + float(s["end"])) * 0.5
                d = abs(p_mid - s_mid)
                if d <= tol and d < best_dist:
                    best_dist = d
                    best = s
            text = str(p["text"]).strip()
            if best and str(best.get("text", "")).strip():
                text = f"{text}\n{str(best['text']).strip()}"
                matched += 1
            merged.append({"start": p["start"], "end": p["end"], "text": text})
        out = cls._write_segments(merged, output_path, target_format)
        return {"output_path": str(out), "total": len(merged), "matched": matched}

    # ==================== 2. 视频去黑边 / 裁切 / 旋转 / 翻转 ====================

    def detect_black_bars(self, video_path: Path) -> dict[str, Any]:
        """利用 FFmpeg cropdetect 探测视频黑边并给出建议 crop 参数。"""
        src = Path(video_path).expanduser().resolve()
        stderr = self._run_ffmpeg([
            "-i", str(src),
            "-t", "5",
            "-vf", "cropdetect=24:16:0",
            "-f", "null",
            "-",
        ])
        matches = re.findall(r"crop=(\d+:\d+:\d+:\d+)", stderr)
        crop_str = matches[-1] if matches else ""
        return {"crop": crop_str, "detected": bool(crop_str)}

    def transform_video(
        self,
        input_path: Path,
        output_path: Path,
        crop: str = "",
        rotate: int = 0,
        flip_h: bool = False,
        flip_v: bool = False,
        auto_crop: bool = False,
    ) -> dict[str, Any]:
        """对视频执行自动去黑边、指定裁切、90/180/270° 旋转与水平/垂直镜像。"""
        src = Path(input_path).expanduser().resolve()
        out = Path(output_path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)

        filters: list[str] = []
        used_crop = crop.strip()
        if auto_crop and not used_crop:
            det = self.detect_black_bars(src)
            used_crop = det.get("crop", "")
        if used_crop:
            filters.append(f"crop={used_crop}")

        rot = int(rotate) % 360
        if rot == 90:
            filters.append("transpose=1")
        elif rot == 180:
            filters.append("transpose=2,transpose=2")
        elif rot == 270:
            filters.append("transpose=2")

        if flip_h:
            filters.append("hflip")
        if flip_v:
            filters.append("vflip")

        args = ["-i", str(src)]
        if filters:
            args.extend(["-vf", ",".join(filters), "-c:a", "copy"])
        else:
            args.extend(["-c", "copy"])
        args.append(str(out))
        self._run_ffmpeg(args)
        return {"output_path": str(out), "filters": filters, "crop": used_crop}

    # ==================== 3. 视频 BGM 混音 / 音轨替换 ====================

    def mix_video_bgm(
        self,
        video_path: Path,
        audio_path: Path,
        output_path: Path,
        mode: str = "mix",
        orig_volume: float = 1.0,
        bgm_volume: float = 0.35,
        loop_bgm: bool = True,
    ) -> dict[str, Any]:
        """替换视频音轨或将 BGM 与原声按比例混音（支持循环至视频结束）。"""
        v_src = Path(video_path).expanduser().resolve()
        a_src = Path(audio_path).expanduser().resolve()
        out = Path(output_path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)

        a_inputs = ["-stream_loop", "-1", "-i", str(a_src)] if loop_bgm else ["-i", str(a_src)]
        m = (mode or "mix").strip().lower()
        if m == "replace":
            args = [
                "-i", str(v_src),
                *a_inputs,
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-c:v", "copy",
                "-af", f"volume={max(0.0, float(bgm_volume)):.2f}",
                "-shortest",
                str(out),
            ]
        else:
            fc = (
                f"[0:a]volume={max(0.0, float(orig_volume)):.2f}[a0];"
                f"[1:a]volume={max(0.0, float(bgm_volume)):.2f}[a1];"
                "[a0][a1]amix=inputs=2:duration=first:dropout_transition=2[aout]"
            )
            args = [
                "-i", str(v_src),
                *a_inputs,
                "-filter_complex", fc,
                "-map", "0:v:0",
                "-map", "[aout]",
                "-c:v", "copy",
                "-shortest",
                str(out),
            ]
        self._run_ffmpeg(args)
        return {"output_path": str(out), "mode": m}

    # ==================== 4. 音频降噪 / 声道处理 / 波形图导出 ====================

    def process_audio_effects(
        self,
        input_path: Path,
        output_path: Path,
        denoise: bool = True,
        denoise_nf: float = -25.0,
        channel_mode: str = "keep",
        bass_db: float = 0.0,
        treble_db: float = 0.0,
    ) -> dict[str, Any]:
        """音频 FFT 降噪（afftdn）、高低音均衡与声道转换（mono/left/right/swap）。"""
        src = Path(input_path).expanduser().resolve()
        out = Path(output_path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)

        filters: list[str] = []
        if denoise:
            nf = max(-80.0, min(float(denoise_nf), -10.0))
            filters.append(f"afftdn=nf={nf:.1f}")
        if abs(float(bass_db)) > 0.1:
            filters.append(f"bass=g={float(bass_db):.1f}")
        if abs(float(treble_db)) > 0.1:
            filters.append(f"treble=g={float(treble_db):.1f}")

        ch = (channel_mode or "keep").strip().lower()
        extra_args: list[str] = []
        if ch == "mono":
            extra_args.extend(["-ac", "1"])
        elif ch == "left":
            filters.append("pan=mono|c0=FL")
        elif ch == "right":
            filters.append("pan=mono|c0=FR")
        elif ch == "swap":
            filters.append("pan=stereo|c0=c1|c1=c0")

        args = ["-i", str(src)]
        if filters:
            args.extend(["-af", ",".join(filters)])
        args.extend(extra_args)
        args.append(str(out))
        self._run_ffmpeg(args)
        return {"output_path": str(out), "filters": filters, "channel_mode": ch}

    def render_waveform_png(
        self,
        input_path: Path,
        output_path: Path,
        width: int = 1280,
        height: int = 320,
        color: str = "#4FACFE",
    ) -> dict[str, Any]:
        """使用 FFmpeg showwavespic 导出高清音频波形 PNG 图。"""
        src = Path(input_path).expanduser().resolve()
        out = Path(output_path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        w = max(320, min(int(width), 4096))
        h = max(120, min(int(height), 1080))
        raw_col = (color or "#4FACFE").strip()
        if raw_col.startswith("#"):
            ff_col = f"0x{raw_col[1:]}"
        elif re.fullmatch(r"[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", raw_col):
            ff_col = f"0x{raw_col}"
        else:
            ff_col = raw_col
        self._run_ffmpeg([
            "-i", str(src),
            "-filter_complex", f"showwavespic=s={w}x{h}:colors={ff_col}",
            "-frames:v", "1",
            str(out),
        ])
        return {"output_path": str(out), "width": w, "height": h}
