# -*- coding: utf-8 -*-
"""媒体创作进阶服务（零新增依赖，复用 FFmpeg + OpenCV + Pillow）：
- 视频缩略图预览墙（Contact Sheet）
- 音频分轨切片（固定时长 / 时间点与 CUE 表 / 静音段拆分）
- 双视频分屏对比、画中画叠加（PiP）与绿幕抠像（Chroma Key）
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Optional

import cv2
from PIL import Image, ImageDraw

from services.ffmpeg_service import FFmpegService


class MediaCreativeService:
    """高阶音视频创作与批处理服务。"""

    def __init__(self, ffmpeg_service: Optional[FFmpegService] = None) -> None:
        self.ffmpeg_service = ffmpeg_service

    def _ffmpeg(self) -> str:
        if self.ffmpeg_service is not None:
            path = self.ffmpeg_service.get_ffmpeg_path()
            if path:
                return str(path)
        return "ffmpeg"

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
            raise RuntimeError(f"FFmpeg 执行失败:\n{(proc.stderr or '')[-800:]}")
        return proc.stderr or ""

    @staticmethod
    def _fmt_ts(seconds: float) -> str:
        sec = max(0, int(round(seconds)))
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

    @staticmethod
    def _parse_ts(text: str) -> float:
        parts = [float(p) for p in text.strip().split(":")]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        return parts[0]

    # ------------------------------------------------------------------ #
    # 1. 视频缩略图预览墙（Contact Sheet）
    # ------------------------------------------------------------------ #

    @classmethod
    def generate_contact_sheet(
        cls,
        video_path: Path,
        output_path: Path,
        cols: int = 4,
        rows: int = 4,
        tile_width: int = 320,
        show_timestamps: bool = True,
    ) -> dict[str, Any]:
        """均匀抽取视频关键帧拼接成带文件信息头和时间戳的高清预览墙。"""
        src = Path(video_path)
        if not src.is_file():
            raise FileNotFoundError(f"视频文件不存在: {src}")

        cap = cv2.VideoCapture(str(src))
        if not cap.isOpened():
            raise RuntimeError(f"无法打开视频文件: {src}")
        try:
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            vw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1280)
            vh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 720)
            duration = total_frames / fps if fps > 0 and total_frames > 0 else 0.0

            cols = max(1, min(int(cols), 10))
            rows = max(1, min(int(rows), 12))
            tile_w = max(120, min(int(tile_width), 800))
            tile_h = max(68, int(round(tile_w * vh / max(1, vw))))
            n_tiles = cols * rows

            frames: list[tuple[Image.Image, float]] = []
            for idx in range(n_tiles):
                ratio = (idx + 0.5) / n_tiles
                frame_idx = int(min(max(0, total_frames - 1), round(ratio * total_frames))) if total_frames > 0 else idx
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
                ok, bgr = cap.read()
                if not ok or bgr is None:
                    continue
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                pil_im = Image.fromarray(rgb).resize((tile_w, tile_h), Image.Resampling.LANCZOS)
                ts = frame_idx / fps if fps > 0 else 0.0
                frames.append((pil_im, ts))
        finally:
            cap.release()

        if not frames:
            raise RuntimeError("未能从视频中读取到有效帧")

        pad = 10
        header_h = 54
        canvas_w = cols * tile_w + (cols + 1) * pad
        canvas_h = header_h + rows * tile_h + (rows + 1) * pad
        sheet = Image.new("RGB", (canvas_w, canvas_h), (20, 22, 28))
        draw = ImageDraw.Draw(sheet)

        size_mb = src.stat().st_size / (1024 * 1024)
        meta_line = f"{src.name}  |  {vw}x{vh}  |  {fps:.2f} fps  |  {cls._fmt_ts(duration)}  |  {size_mb:.2f} MB"
        draw.text((pad, 18), meta_line, fill=(235, 240, 248))

        for idx, (im, ts) in enumerate(frames):
            r, c = divmod(idx, cols)
            x = pad + c * (tile_w + pad)
            y = header_h + pad + r * (tile_h + pad)
            sheet.paste(im, (x, y))
            if show_timestamps:
                badge = cls._fmt_ts(ts)
                bw = len(badge) * 7 + 12
                draw.rectangle([x + tile_w - bw - 6, y + tile_h - 24, x + tile_w - 6, y + tile_h - 6], fill=(0, 0, 0))
                draw.text((x + tile_w - bw, y + tile_h - 21), badge, fill=(255, 255, 255))

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out)
        return {
            "output_path": str(out),
            "width": canvas_w,
            "height": canvas_h,
            "frames_captured": len(frames),
            "duration_seconds": round(duration, 2),
        }

    # ------------------------------------------------------------------ #
    # 2. 音频分轨切片（固定时长 / 时间点与 CUE / 静音段拆分）
    # ------------------------------------------------------------------ #

    @classmethod
    def parse_cue_or_timestamps(cls, text: str) -> list[dict[str, Any]]:
        """解析 CUE 表或 `HH:MM:SS 标题` 时间点列表。"""
        raw = (text or "").strip()
        if not raw:
            return []
        tracks: list[dict[str, Any]] = []
        # 检查是否 CUE 格式
        if re.search(r"^\s*TRACK\s+\d+\s+AUDIO", raw, re.I | re.M):
            cur_title = ""
            for line in raw.splitlines():
                tm = re.match(r'^\s*TITLE\s+"?([^"]+)"?', line, re.I)
                if tm:
                    cur_title = tm.group(1).strip()
                im = re.match(r"^\s*INDEX\s+01\s+(\d+):(\d+):(\d+)", line, re.I)
                if im:
                    sec = int(im.group(1)) * 60 + int(im.group(2)) + int(im.group(3)) / 75.0
                    tracks.append({"start": round(sec, 3), "title": cur_title or f"track_{len(tracks)+1:02d}"})
            return tracks

        for line in raw.splitlines():
            ln = line.strip()
            if not ln:
                continue
            m = re.match(r"^(\d+(?::\d{1,2}){0,2}(?:\.\d+)?)\s*(.*)$", ln)
            if m:
                sec = cls._parse_ts(m.group(1))
                title = m.group(2).strip(" -|") or f"part_{len(tracks)+1:02d}"
                tracks.append({"start": round(sec, 3), "title": title})
        tracks.sort(key=lambda x: x["start"])
        return tracks

    def split_audio_fixed(self, audio_path: Path, output_dir: Path, segment_seconds: int = 300) -> dict[str, Any]:
        """按固定时长无损切片音频。"""
        src = Path(audio_path)
        if not src.is_file():
            raise FileNotFoundError(f"音频文件不存在: {src}")
        seg = max(1, int(segment_seconds))
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = src.suffix or ".mp3"
        safe_stem = src.stem.replace("%", "%%")
        pattern = out_dir / f"{safe_stem}_seg_%03d{ext}"
        self._run_ffmpeg(["-i", str(src), "-f", "segment", "-segment_time", str(seg), "-c", "copy", str(pattern)])
        files = sorted(str(p) for p in out_dir.glob(f"{src.stem}_seg_*{ext}"))
        return {"mode": "fixed", "segment_seconds": seg, "count": len(files), "files": files}

    def split_audio_by_timestamps(self, audio_path: Path, output_dir: Path, cue_or_lines: str) -> dict[str, Any]:
        """按时间点列表或 CUE 表分轨导出多段音频。"""
        src = Path(audio_path)
        if not src.is_file():
            raise FileNotFoundError(f"音频文件不存在: {src}")
        tracks = self.parse_cue_or_timestamps(cue_or_lines)
        if not tracks:
            raise ValueError("未解析到有效的时间点或 CUE 音轨（格式示例：00:00 开场）")

        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = src.suffix or ".mp3"
        files = []
        for idx, tr in enumerate(tracks):
            safe_title = re.sub(r'[\\/:*?"<>|]+', "_", tr["title"]).strip() or f"track_{idx+1:02d}"
            dst = out_dir / f"{idx+1:02d}_{safe_title}{ext}"
            args = ["-ss", str(tr["start"])]
            if idx + 1 < len(tracks):
                dur = max(0.2, tracks[idx + 1]["start"] - tr["start"])
                args.extend(["-t", f"{dur:.3f}"])
            args.extend(["-i", str(src), "-c", "copy", "-avoid_negative_ts", "make_zero", str(dst)])
            self._run_ffmpeg(args)
            files.append(str(dst))
        return {"mode": "timestamps", "count": len(files), "files": files, "tracks": tracks}

    def split_audio_by_silence(
        self,
        audio_path: Path,
        output_dir: Path,
        noise_db: float = -35.0,
        min_silence: float = 0.8,
    ) -> dict[str, Any]:
        """检测静音停顿点并自动把音频切分成多段。"""
        src = Path(audio_path)
        if not src.is_file():
            raise FileNotFoundError(f"音频文件不存在: {src}")
        stderr = self._run_ffmpeg([
            "-i", str(src),
            "-af", f"silencedetect=noise={float(noise_db)}dB:d={max(0.2, float(min_silence))}",
            "-f", "null", "-",
        ])
        ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", stderr)]
        starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9.]+)", stderr)]
        cut_points = [0.0]
        for s, e in zip(starts, ends):
            mid = round((s + e) / 2.0, 3)
            if mid - cut_points[-1] >= 1.0:
                cut_points.append(mid)

        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = src.suffix or ".mp3"
        files = []
        for idx, st in enumerate(cut_points):
            dst = out_dir / f"{src.stem}_clip_{idx+1:03d}{ext}"
            args = ["-ss", f"{st:.3f}"]
            if idx + 1 < len(cut_points):
                args.extend(["-t", f"{cut_points[idx+1] - st:.3f}"])
            args.extend(["-i", str(src), "-c", "copy", "-avoid_negative_ts", "make_zero", str(dst)])
            self._run_ffmpeg(args)
            files.append(str(dst))
        return {"mode": "silence", "cut_points": cut_points, "count": len(files), "files": files}

    # ------------------------------------------------------------------ #
    # 3. 双视频分屏对比 / 画中画 / 绿幕抠像
    # ------------------------------------------------------------------ #

    def compare_videos_split(
        self,
        video_a: Path,
        video_b: Path,
        output_path: Path,
        layout: str = "hstack",
        target_height: int = 720,
    ) -> dict[str, Any]:
        """将两个视频合成左右 (hstack) 或上下 (vstack) 同步分屏对比视频。"""
        pa, pb = Path(video_a), Path(video_b)
        if not pa.is_file() or not pb.is_file():
            raise FileNotFoundError("请提供两个存在的视频文件")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        h = max(240, int(target_height) // 2 * 2)
        if layout == "vstack":
            fc = f"[0:v]scale=1280:-2[v0];[1:v]scale=1280:-2[v1];[v0][v1]vstack=inputs=2[v]"
        else:
            fc = f"[0:v]scale=-2:{h}[v0];[1:v]scale=-2:{h}[v1];[v0][v1]hstack=inputs=2[v]"
        self._run_ffmpeg([
            "-i", str(pa),
            "-i", str(pb),
            "-filter_complex", fc,
            "-map", "[v]",
            "-map", "0:a?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-shortest",
            str(out),
        ])
        return {"output_path": str(out), "layout": layout}

    def compose_pip_video(
        self,
        main_video: Path,
        pip_video: Path,
        output_path: Path,
        position: str = "bottom_right",
        scale_ratio: float = 0.28,
        margin: int = 24,
    ) -> dict[str, Any]:
        """将副视频以画中画（PiP）小窗叠加到主视频四角。"""
        pm, pp = Path(main_video), Path(pip_video)
        if not pm.is_file() or not pp.is_file():
            raise FileNotFoundError("请提供主视频与画中画视频文件")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        ratio = max(0.1, min(0.6, float(scale_ratio)))
        m = max(0, int(margin))
        pos_map = {
            "top_left": f"{m}:{m}",
            "top_right": f"W-w-{m}:{m}",
            "bottom_left": f"{m}:H-h-{m}",
            "bottom_right": f"W-w-{m}:H-h-{m}",
        }
        xy = pos_map.get(position, pos_map["bottom_right"])
        fc = f"[1:v][0:v]scale2ref=w=iw*{ratio:.3f}:h=-2[pip][base];[base][pip]overlay={xy}:shortest=1[v]"
        self._run_ffmpeg([
            "-i", str(pm),
            "-i", str(pp),
            "-filter_complex", fc,
            "-map", "[v]",
            "-map", "0:a?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            str(out),
        ])
        return {"output_path": str(out), "position": position, "scale_ratio": ratio}

    def chroma_key_video(
        self,
        fg_video: Path,
        bg_media: Path,
        output_path: Path,
        key_color: str = "0x00FF00",
        similarity: float = 0.25,
        blend: float = 0.1,
    ) -> dict[str, Any]:
        """FFmpeg colorkey 绿幕/蓝幕抠像并替换背景图片或背景视频。"""
        pfg, pbg = Path(fg_video), Path(bg_media)
        if not pfg.is_file() or not pbg.is_file():
            raise FileNotFoundError("请提供绿幕前景视频与背景图片/视频")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        kc = key_color.strip()
        if kc.startswith("#"):
            kc = "0x" + kc[1:]
        is_img = pbg.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
        bg_inputs = ["-loop", "1", "-i", str(pbg)] if is_img else ["-stream_loop", "-1", "-i", str(pbg)]
        fc = (
            f"[1:v]colorkey={kc}:{float(similarity):.2f}:{float(blend):.2f}[ckout];"
            f"[0:v][ckout]scale2ref[bg][fg];"
            f"[bg][fg]overlay=shortest=1[v]"
        )
        self._run_ffmpeg([
            *bg_inputs,
            "-i", str(pfg),
            "-filter_complex", fc,
            "-map", "[v]",
            "-map", "1:a?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-shortest",
            str(out),
        ])
        return {"output_path": str(out), "key_color": kc}
