"""Stream video through a frame transform, then publish the completed export atomically."""

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from fractions import Fraction
from math import ceil, isfinite
from pathlib import Path
from queue import Empty, Full, Queue
import subprocess
import tempfile
import threading

import numpy as np

from services.ffmpeg_service import FFmpegService, _decode_ffmpeg_stderr
from services.video_native import TimedFrame, try_native_export


def _encoding_options(suffix, gpu_encoder, crf):
    if suffix == ".webm":
        return "libvpx-vp9", {"crf": str(crf), "b:v": "0", "row-mt": "1"}
    if suffix in {".mpeg", ".mpg", ".wmv"}:
        codec = "wmv2" if suffix == ".wmv" else "mpeg2video"
        return codec, {"q:v": str(max(2, min(31, round(crf / 3))))}
    codec = gpu_encoder or "libx264"
    if codec.endswith("_nvenc"):
        return codec, {"cq": str(crf), "preset": "p4"}
    if codec.endswith("_amf"):
        return codec, {"quality": "balanced", "rc": "vbr_peak",
                       "qmin": str(max(0, crf - 5)), "qmax": str(min(51, crf + 5))}
    if codec.endswith("_qsv"):
        return codec, {"global_quality": str(crf)}
    if codec.endswith("_videotoolbox"):
        return codec, {"q:v": str(max(1, round(100 * (1 - crf / 51))))}
    return codec, {"preset": "medium", "crf": str(crf)}


@contextmanager
def _ffmpeg_pipe(command, *, writing, cwd=None):
    stage = "视频编码" if writing else "视频解码"
    pipes = {"stdin": subprocess.PIPE} if writing else {"stdout": subprocess.PIPE}
    # Error output can exceed an OS pipe while Python is busy with inference.
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stderr=errors, cwd=cwd, **pipes,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        pipe = process.stdin if writing else process.stdout
        def check_exit():
            if process.wait():
                errors.seek(0)
                reason = _decode_ffmpeg_stderr(errors.read()).strip()
                raise RuntimeError(f"{stage}失败：{reason or process.returncode}")
        try:
            yield pipe
            pipe.close()
            check_exit()
        except BrokenPipeError:
            if writing:
                check_exit()
            raise
        finally:
            if process.poll() is None:
                process.kill()
            with suppress(OSError):
                pipe.close()
            process.wait()


def _decoded_frames(reader, width, height, stop_event: threading.Event | None = None) -> Iterator[np.ndarray]:
    size = width * height * 3
    q: Queue = Queue(maxsize=10)
    err_holder: list = [None]
    ev = stop_event or threading.Event()

    def _prefetch():
        try:
            while not ev.is_set():
                data = reader.read(size)
                if not data:
                    break
                if len(data) != size:
                    raise RuntimeError("视频解码产生了不完整的帧")
                arr = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)
                while not ev.is_set():
                    try:
                        q.put(arr, timeout=0.05)
                        break
                    except Full:
                        continue
        except BaseException as exc:
            err_holder[0] = exc
        finally:
            while not ev.is_set():
                try:
                    q.put(None, timeout=0.05)
                    break
                except Full:
                    continue

    t = threading.Thread(target=_prefetch, name="video-pipe-prefetch", daemon=True)
    t.start()
    try:
        while True:
            if err_holder[0] is not None:
                raise err_holder[0]
            try:
                item = q.get(timeout=0.05)
            except Empty:
                if ev.is_set():
                    break
                continue
            if item is None:
                if err_holder[0] is not None:
                    raise err_holder[0]
                break
            yield item
    finally:
        ev.set()
        while True:
            try:
                q.get_nowait()
            except Empty:
                break
        t.join(timeout=2.0)


def _pipe_timeline(decode, path, fps, limit, cancelled):
    """Record display timestamps on disk for FFmpeg's raw-pipe compatibility path."""
    command = decode.copy()
    if limit > 0:
        command += ["-frames:v", str(limit + 1)]
    command += ["-enc_time_base", "demux", "-c:v", "wrapped_avframe", "-f", "framecrc", "-"]
    tb = None
    count = end = 0
    regular = True
    with path.open("w", encoding="ascii") as timeline, _ffmpeg_pipe(command, writing=False) as stream:
        for line in stream:
            if cancelled and cancelled():
                raise InterruptedError("视频处理已取消")
            if line.startswith(b"#tb "):
                tb = Fraction(line.split(b":", 1)[1].strip().decode())
            if line.startswith(b"#") or not line.strip():
                continue
            _, _, pts, duration, *_ = line.split(b",")
            pts = int(pts)
            if limit > 0 and count == limit:
                if pts > last_pts:
                    duration = pts - last_pts
                    end = pts * tb
                    regular = regular and duration * tb == 1 / fps
                continue
            duration = int(duration) or max(1, round(1 / (fps * tb)))
            regular = regular and pts * tb == count / fps and duration * tb == 1 / fps
            timeline.write(f"{count} {pts} {tb.numerator}/{tb.denominator}\n")
            last_pts = pts
            end = (pts + duration) * tb
            count += 1
    if not count:
        raise ValueError("未处理到任何视频帧")
    return count, regular, end, last_pts * tb, duration * tb


class _PipeFrames:
    def __init__(self, reader, width, height, timeline, last_duration=Fraction(0), stop_event=None):
        self.frames = _decoded_frames(reader, width, height, stop_event=stop_event)
        self.timeline = timeline
        self.start = None
        self.timestamp = 0.0
        self.timestamp_fraction = Fraction(0)
        self.duration_fraction = last_duration

    def close(self):
        with suppress(Exception):
            self.frames.close()

    def __iter__(self):
        return self

    def __next__(self):
        frame = next(self.frames)
        entry = self.timeline.readline()
        if not entry:
            raise ValueError("视频帧数超过源时间轴")
        _, pts, base = entry.split()
        time = int(pts) * Fraction(base)
        if self.start is None:
            self.start = time
        self.timestamp_fraction = time - self.start
        self.timestamp = float(self.timestamp_fraction)
        return frame


_NTSC_FPS_FRACTIONS: tuple[tuple[float, Fraction], ...] = (
    (23.976, Fraction(24000, 1001)),
    (29.97, Fraction(30000, 1001)),
    (47.952, Fraction(48000, 1001)),
    (59.94, Fraction(60000, 1001)),
    (119.88, Fraction(120000, 1001)),
    (239.76, Fraction(240000, 1001)),
)


def parse_target_fps_fraction(target_fps: float | int | str | Fraction) -> Fraction:
    """解析目标帧率为精确有理数 Fraction（自动对齐常见 NTSC 帧率并限制合法范围 1~240 fps）。"""
    if isinstance(target_fps, Fraction):
        val = float(target_fps)
        if not isfinite(val) or not 1.0 <= val <= 240.0:
            raise ValueError("目标帧率必须在 1 到 240 fps 之间")
        return target_fps
    try:
        val = float(target_fps)
    except (TypeError, ValueError) as exc:
        raise ValueError("目标帧率必须是有效数字") from exc
    if not isfinite(val) or not 1.0 <= val <= 240.0:
        raise ValueError("目标帧率必须在 1 到 240 fps 之间")
    for approx, exact in _NTSC_FPS_FRACTIONS:
        if abs(val - approx) < 5e-4:
            return exact
    return Fraction(str(val)).limit_denominator(10_000)


def process_video_frames(
    ff: FFmpegService, source: Path, destination: Path,
    transform: Callable[[Iterable[np.ndarray], float | Fraction], Iterable[np.ndarray | TimedFrame]],
    *, scale=1.0, crf=23, use_gpu=True, progress=None, max_frames=0, cancelled=None,
    fps_multiplier=1.0,
    target_fps: float | int | Fraction | None = None,
    deinterlace=False,
):
    """Decode, transform and encode once. Publish only a complete video, with source audio."""
    if cancelled and cancelled():
        raise InterruptedError("视频处理已取消")
    info = ff.safe_probe(str(source)) or {}
    stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"
                   and not s.get("disposition", {}).get("attached_pic")), None)
    if not stream:
        raise ValueError(f"无法读取视频流：{source.name}")
    width, height = int(stream["width"]), int(stream["height"])
    rotation = next((s["rotation"] for s in stream.get("side_data_list", []) if "rotation" in s),
                    stream.get("tags", {}).get("rotate", 0))
    if round(float(rotation)) % 180 == 90:
        width, height = height, width
    fps = next((Fraction(stream[k]) for k in ("avg_frame_rate", "r_frame_rate")
                if stream.get(k) not in (None, "N/A", "0/0", "0/1", "0")), None)
    if not fps or fps <= 0:
        raise ValueError("无法读取视频帧率")
    if target_fps is not None:
        output_fps = parse_target_fps_fraction(target_fps)
    else:
        if not isfinite(float(fps_multiplier)) or not 1 <= fps_multiplier <= 10:
            raise ValueError("插帧倍率必须在 1 到 10 之间")
        output_fps = fps * Fraction(str(fps_multiplier)).limit_denominator(10_000) if fps_multiplier != 1 else None
    duration = stream.get("duration") or info.get("format", {}).get("duration") or 0
    count_hint = stream.get("nb_frames") or ""
    total = int(count_hint) if str(count_hint).isdigit() else 0
    if not total and duration != "N/A":
        total = round(float(duration) * float(fps))
    out_w, out_h = int(width * scale), int(height * scale)
    sar = stream.get("sample_aspect_ratio")
    sar = Fraction(sar.replace(":", "/")) if sar and sar not in {"N/A", "0:1"} else Fraction(1)
    if round(float(rotation)) % 180 == 90:
        sar = 1 / sar
    if min(out_w, out_h) <= 0:
        raise ValueError("输出视频尺寸必须大于零")
    sar *= Fraction(width * out_h, height * out_w)
    suffix = destination.suffix.lower()
    hardware = None
    if use_gpu and max(out_w, out_h) <= 4096 and out_w % 2 == 0 and out_h % 2 == 0:
        hardware = ff.get_preferred_gpu_encoder()
        # 某些 NVENC 驱动拒绝 128×96 等小尺寸，原生和管道两条导出路径都使用同一编码选择。
        if hardware and hardware.endswith("_nvenc") and min(out_w, out_h) < 128:
            hardware = None
    codec_options = _encoding_options(suffix, hardware, crf)
    audio_codec = "copy" if source.suffix.lower() == suffix else {
        ".webm": "libopus", ".wmv": "wmav2", ".mpg": "mp2", ".mpeg": "mp2",
    }.get(suffix, "aac")
    angle = float(rotation) % 360
    # Arbitrary rotations and reflected display matrices need FFmpeg's full autorotate filter.
    matrix = next((d["displaymatrix"] for d in stream.get("side_data_list", []) if d.get("displaymatrix")), "")
    rows = [line.split(":")[1].split() for line in matrix.splitlines() if ":" in line]
    reflected = False
    if len(rows) >= 2 and len(rows[0]) >= 2 and len(rows[1]) >= 2:
        a, b = map(int, rows[0][:2])
        c, d = map(int, rows[1][:2])
        reflected = a * d - b * c < 0
    interlaced = deinterlace and stream.get("field_order") in {"tt", "bb", "tb", "bt"}
    source_end = None
    if stream.get("duration") not in (None, "N/A", "0"):
        start = stream.get("start_time")
        source_end = Fraction(str(stream["duration"])) + (Fraction(str(start)) if start not in (None, "N/A") else 0)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        pending = Path(tmp) / destination.name
        count = None
        if angle % 90 == 0 and not reflected and not interlaced:
            count = try_native_export(source, pending, stream["index"], fps, transform,
                                      width=out_w, height=out_h, rotation=int(angle), sar=sar,
                                      codec_options=codec_options, audio_codec=audio_codec, use_gpu=use_gpu,
                                      total=ceil(total * output_fps / fps) if output_fps else total,
                                      progress=progress, max_frames=max_frames,
                                      output_fps=output_fps)
        if count is None:
            count = _pipe_export(ff, source, pending, stream["index"], fps, transform, width, height,
                                 out_w, out_h, codec_options, audio_codec, use_gpu, progress, max_frames, sar, cancelled,
                                 output_fps, interlaced, source_end)
        if cancelled and cancelled():
            raise InterruptedError("视频处理已取消")
        pending.replace(destination)
    return count


def _pipe_export(ff, source, pending, stream_index, fps, transform, width, height,
                 out_w, out_h, codec_options, audio_codec, use_gpu, progress, max_frames, sar, cancelled,
                 output_fps=None, interlaced=False, source_end=None):
    binary = ff.get_ffmpeg_path()
    if not binary:
        raise FileNotFoundError("未找到 FFmpeg")
    base = [binary, "-hide_banner", "-loglevel", "error", "-nostdin"]
    decode = list(base)
    if use_gpu:
        # Let FFmpeg select the device and fall back for unsupported input codecs.
        decode += ["-hwaccel", "auto"]
    source = source.resolve()
    pending = pending.resolve()
    decode += ["-i", str(source), "-map", f"0:{stream_index}", "-fps_mode", "passthrough"]
    if interlaced:
        decode += ["-vf", "yadif=mode=send_frame:parity=auto:deint=interlaced"]
    timeline = pending.parent / "timestamps.txt"
    total, regular, end, last_pts, last_duration = _pipe_timeline(decode, timeline, fps, max_frames, cancelled)
    if max_frames <= 0 and source_end is not None and source_end > last_pts:
        # 解码后的末帧 packet duration 可能仍对应 B 帧解码顺序，使用流的显示终点。
        end, last_duration = source_end, source_end - last_pts
    with timeline.open(encoding="ascii") as timestamps:
        _, first_pts, first_base = timestamps.readline().split()
        first_time = int(first_pts) * Fraction(first_base)
    expected = ceil((end - first_time) * output_fps) if output_fps else total
    if max_frames > 0:
        decode += ["-frames:v", str(max_frames)]
    decode += ["-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
    encode = base + ["-y"]
    if output_fps:
        encode += ["-itsoffset", str(float(first_time))]
    encode += ["-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{out_w}x{out_h}",
               "-framerate", str(output_fps or fps), "-i", "pipe:0"]
    if output_fps:
        # 对音频输入限时，输出级 -t 会按帧率取整并丢弃不足一帧的末帧。
        encode += ["-t", str(float(end))]
    encode += ["-i", str(source), "-map", "0:v:0", "-map", "1:a:0?", "-c:a", audio_codec]
    if audio_codec != "copy":
        encode += ["-b:a", "192k"]
    codec, options = codec_options
    encode += ["-c:v", codec]
    for key, value in options.items():
        encode += [f"-{key}", value]
    if output_fps or not regular:
        # 避免 VFR 的尾帧时长在 B 帧重排后被 MP4 封装器重新推导。
        encode += ["-bf", "0"]
    encode += ["-pix_fmt", "yuv444p" if out_w % 2 or out_h % 2 else "yuv420p"]
    filters = [f"setsar={sar}:max=65535"]
    if output_fps:
        last_output_pts = first_time + (expected - 1) / output_fps
        tail = end - last_output_pts
        expression = f"if(eq(PTS,round(({last_output_pts})/TB)),round(({tail})/TB),DURATION)"
        encode += ["-fps_mode", "passthrough", "-enc_time_base", "1:1000000",
                   "-bsf:v", "setts=pts=PTS:dts=DTS:duration='" + expression + "'"]
    elif not regular:
        filters.insert(0, "fsync=file=timestamps.txt")
        # fsync emits a single tick for the last frame. Restore its display duration.
        duration_expr = f"if(eq(PTS,round(({last_pts})/TB)),round(({last_duration})/TB),DURATION)"
        encode += ["-fps_mode", "passthrough", "-enc_time_base", "filter", "-bsf:v",
                   "setts=pts=PTS:dts=DTS:duration='" + duration_expr + "'"]
    encode += ["-vf", ",".join(filters)]
    if max_frames > 0 and not output_fps:
        encode += ["-t", str(float(end))]
    with (timeline.open(encoding="ascii") as times,
          _ffmpeg_pipe(decode, writing=False) as reader,
          _ffmpeg_pipe(encode + [str(pending)], writing=True, cwd=pending.parent) as writer):
        read_stop_ev = threading.Event()
        stop_ev = threading.Event()
        write_q: Queue = Queue(maxsize=10)
        write_err: list = [None]

        def _writer_loop():
            try:
                while not stop_ev.is_set():
                    try:
                        buf = write_q.get(timeout=0.05)
                    except Empty:
                        continue
                    if buf is None:
                        return
                    writer.write(memoryview(buf))
            except BaseException as exc:
                write_err[0] = exc
                stop_ev.set()

        wt = threading.Thread(target=_writer_loop, name="video-pipe-encode", daemon=True)
        wt.start()
        frames = _PipeFrames(reader, width, height, times, last_duration, stop_event=read_stop_ev)
        count = 0
        try:
            for transformed in transform(frames, output_fps or float(fps)):
                if write_err[0] is not None:
                    raise write_err[0]
                frame = transformed.pixels if isinstance(transformed, TimedFrame) else transformed
                if frame.dtype != np.uint8 or frame.shape != (out_h, out_w, 3):
                    raise ValueError("处理后的帧尺寸或格式错误")
                contig = np.ascontiguousarray(frame)
                while not stop_ev.is_set():
                    if write_err[0] is not None:
                        raise write_err[0]
                    try:
                        write_q.put(contig, timeout=0.05)
                        break
                    except Full:
                        continue
                count += 1
                if progress:
                    progress(count, expected)
            if count != expected or times.readline():
                raise ValueError("处理后的帧数与输入不一致")
            while not stop_ev.is_set():
                if write_err[0] is not None:
                    raise write_err[0]
                try:
                    write_q.put(None, timeout=0.05)
                    break
                except Full:
                    continue
            wt.join()
            if write_err[0] is not None:
                raise write_err[0]
        except BaseException:
            read_stop_ev.set()
            stop_ev.set()
            while True:
                try:
                    write_q.get_nowait()
                except Empty:
                    break
            wt.join(timeout=3.0)
            frames.close()
            raise
        finally:
            frames.close()
    return count
