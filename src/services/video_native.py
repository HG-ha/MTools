"""In-process libav frame transport for the desktop video processors."""

from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
from fractions import Fraction
from itertools import chain
from math import ceil
import sys

import numpy as np

from utils import logger


@dataclass
class TimedFrame:
    pixels: np.ndarray
    timestamp: Fraction
    duration: Fraction


def _decoder_device(av, encoder):
    devices = av.codec.hwaccel.hwdevices_available()
    if sys.platform == "darwin":
        candidates = ["videotoolbox"]
    elif encoder and encoder.endswith("_nvenc"):
        candidates = ["cuda"]
    elif sys.platform == "win32":
        candidates = ["d3d11va", "dxva2"]
    else:
        candidates = ["vaapi"]
    return next((av.codec.hwaccel.HWAccel(name) for name in candidates if name in devices), None)


class _TransformFrames:
    """Expose BGR arrays and their playback time while a transform buffers frames."""
    def __init__(self, decoded, time_base):
        self.decoded = decoded
        self.time_base = time_base
        self.start_pts = None
        self.timestamp = 0.0
        self.timestamp_fraction = Fraction(0)
        self.duration_fraction = Fraction(0)
        self.timings = deque()

    def __iter__(self):
        return self

    def __next__(self):
        pixels, pts, duration = next(self.decoded)
        if self.start_pts is None:
            self.start_pts = pts
        self.timestamp_fraction = (pts - self.start_pts) * self.time_base
        self.timestamp = float(self.timestamp_fraction)
        self.duration_fraction = duration * self.time_base
        self.timings.append((pts, duration))
        return pixels


def _decoded_frames(av, src, dst, video, audio, out_audio, *, fps, rotation, limit, copy_audio):
    """Demux video and audio in one pass, including audio around a clip boundary."""
    origin = Fraction(src.start_time or 0, av.time_base)
    video_offset = round(origin / video.time_base)
    audio_offset = round(origin / audio.time_base) if audio else 0
    nominal_duration = max(1, round(1 / (fps * video.time_base)))
    next_pts = video.start_time or 0
    received = 0
    cutoff = None
    pending_audio = deque()
    converter = av.video.reformatter.VideoReformatter()

    def mux_audio(packet):
        if packet.dts is not None:
            packet.dts -= audio_offset
        if packet.pts is not None:
            packet.pts -= audio_offset
        if copy_audio:
            packet.stream = out_audio
            dst.mux(packet)
        else:
            for samples in packet.decode():
                dst.mux(out_audio.encode(samples))

    packets = src.demux(video, audio) if audio else src.demux(video)

    def decoded_video():
        for packet in packets:
            if packet.stream.index == video.index:
                yield from packet.decode()
            elif packet.size and packet.dts is not None:
                if limit <= 0:
                    mux_audio(packet)
                else:
                    pending_audio.append(packet)

    decoded = decoded_video()
    frame = next(decoded, None)
    while frame is not None:
        pts = frame.pts if frame.pts is not None else next_pts
        duration = frame.duration or nominal_duration
        received += 1
        following = next(decoded, None)
        if following is not None and following.pts is not None and following.pts > pts:
            duration = following.pts - pts
        elif following is None and video.duration is not None:
            stream_end = (video.start_time or 0) + video.duration
            if stream_end > pts:
                duration = stream_end - pts
        next_pts = pts + duration
        cutoff = (next_pts if received == limit else pts) * video.time_base
        while pending_audio and pending_audio[0].dts * audio.time_base < cutoff:
            mux_audio(pending_audio.popleft())
        bgr = converter.reformat(frame, format="bgr24")
        plane = bgr.planes[0]
        pixels = np.ndarray((bgr.height, bgr.width, 3), np.uint8,
                            buffer=plane, strides=(plane.line_size, 3, 1))
        if rotation:
            pixels = np.rot90(pixels, rotation // 90)
        yield pixels, pts - video_offset, duration
        if received == limit:
            break
        frame = following

    if limit > 0 and received and audio:
        if received < limit:
            cutoff = next_pts * video.time_base
            while pending_audio and pending_audio[0].dts * audio.time_base < cutoff:
                mux_audio(pending_audio.popleft())
        if not pending_audio:
            for packet in packets:
                if packet.stream.index == audio.index and packet.size and packet.dts is not None:
                    if packet.dts * audio.time_base >= cutoff:
                        break
                    mux_audio(packet)
    if audio and not copy_audio:
        for samples in audio.codec_context.decode(None):
            dst.mux(out_audio.encode(samples))
        dst.mux(out_audio.encode())


def try_native_export(source, pending, stream_index, fps, transform, *, width, height,
                      rotation, sar, codec_options, audio_codec, use_gpu, total, progress, max_frames,
                      output_fps=None):
    """Return None only when initialization fails, before the transform has run."""
    try:
        import av
    except (ImportError, OSError) as exc:
        logger.debug(f"无法加载 PyAV，使用 FFmpeg 视频管道：{exc}")
        return None

    codec, options = codec_options
    opts = options.copy()
    with ExitStack() as stack:
        try:
            accel = _decoder_device(av, codec) if use_gpu else None
            src = stack.enter_context(av.open(str(source), hwaccel=accel))
            video = src.streams[stream_index]
            # 避免帧级并行队列与推理线程池争抢 CPU，并限制高分辨率缓存。
            video.thread_type = "SLICE"
            video.codec_context.thread_count = 2
            audio = next(iter(src.streams.audio), None)
            dst = stack.enter_context(av.open(str(pending), "w"))
            out = dst.add_stream(codec, rate=output_fps or fps)
            out.width, out.height = width, height
            out.codec_context.thread_count = 2
            out.pix_fmt = "yuv444p" if width % 2 or height % 2 else "yuv420p"
            out.codec_context.time_base = Fraction(1, 1_000_000) if output_fps else video.time_base
            if output_fps:
                out.codec_context.max_b_frames = 0
            out.codec_context.sample_aspect_ratio = sar
            out.codec_context.flags |= av.codec.context.Flags.frame_duration
            if "b:v" in opts:
                out.bit_rate = int(opts.pop("b:v"))
            if "q:v" in opts:
                # FFmpeg's -q:v sets the qscale flag and a lambda-scaled global quality.
                opts["global_quality"] = str(int(opts.pop("q:v")) * 118)
                out.codec_context.flags |= av.codec.context.Flags.qscale
            out.options = opts
            out_audio = None
            if audio:
                if audio_codec == "copy":
                    out_audio = dst.add_stream_from_template(audio)
                else:
                    rate = audio.rate
                    rates = av.Codec(audio_codec, "w").audio_rates
                    if rates:
                        rate = min(rates, key=lambda r: abs(r - rate))
                    out_audio = dst.add_stream(audio_codec, rate=rate)
                    layout = audio.layout
                    # PCM in Matroska often carries just a channel count.
                    if all(channel.name == "NONE" for channel in layout.channels):
                        layout = {1: "mono", 2: "stereo"}.get(layout.nb_channels, layout)
                    out_audio.layout = layout
                    out_audio.bit_rate = 192_000
            dst.start_encoding()
            decoded = _decoded_frames(av, src, dst, video, audio, out_audio, fps=fps,
                                     rotation=rotation, limit=max_frames,
                                     copy_audio=audio_codec == "copy")
            stack.callback(decoded.close)
            first = next(decoded, None)
        except (av.FFmpegError, ValueError, NotImplementedError) as exc:
            logger.debug(f"进程内编解码初始化失败，使用 FFmpeg 视频管道：{exc}")
            return None

        if first is None:
            raise ValueError("未处理到任何视频帧")
        frames = _TransformFrames(chain((first,), decoded), video.time_base)
        durations = {}

        def mux_video(packets):
            for packet in packets:
                # Some encoders (including VideoToolbox) replace the display duration
                # with 1 / average_fps. Match by PTS because B-frames may be reordered.
                duration = durations.pop(packet.pts * packet.time_base, None)
                if duration is not None:
                    packet.duration = max(1, round(duration / packet.time_base))
                dst.mux(packet)

        transformed_frames = iter(transform(frames, output_fps or float(fps)))
        if hasattr(transformed_frames, "close"):
            stack.callback(transformed_frames.close)
        count = 0
        try:
            for transformed in transformed_frames:
                timed = isinstance(transformed, TimedFrame)
                pixels = transformed.pixels if timed else transformed
                if pixels.dtype != np.uint8 or pixels.shape != (height, width, 3):
                    raise ValueError("处理后的帧尺寸或格式错误")
                if not timed and not frames.timings:
                    raise ValueError("处理后的帧数超过输入帧数")
                # libav accepts padded rows directly. Only repack rotated or strided pixels.
                if pixels.strides[0] < width * 3 or pixels.strides[1:] != (3, 1):
                    pixels = np.ascontiguousarray(pixels)
                # 编码器拥有独立像素缓冲，异步驱动退出时不再回调 Python 数组所有者。
                result = av.VideoFrame.from_ndarray(pixels, format="bgr24")
                if timed:
                    result.time_base = out.codec_context.time_base
                    start = frames.start_pts * video.time_base
                    result.pts = round((start + transformed.timestamp) / result.time_base)
                    result.duration = max(1, round(transformed.duration / result.time_base))
                    frames.timings.clear()
                else:
                    result.pts, result.duration = frames.timings.popleft()
                    result.time_base = video.time_base
                encoder_tick = out.codec_context.time_base
                pts = round(result.pts * result.time_base / encoder_tick) * encoder_tick
                durations[pts] = result.duration * result.time_base
                mux_video(out.encode(result))
                count += 1
                if progress:
                    progress(count, total)
            if not count or frames.timings or next(frames, None) is not None:
                raise ValueError("处理后的帧数与输入不一致")
            if output_fps and count != ceil((frames.timestamp_fraction + frames.duration_fraction) * output_fps):
                raise ValueError("插帧输出帧数与源时间轴不一致")
            mux_video(out.encode())
        except InterruptedError:
            # 先结束图像生成器，再在原工作线程排空编码器，最后由 ExitStack 关闭容器。
            # 异步硬件编码仍可能持有提交的帧，不能依赖异常后的 GC 代为释放。
            if hasattr(transformed_frames, "close"):
                transformed_frames.close()
            decoded.close()
            try:
                for _ in out.encode():
                    pass
                if out_audio is not None and audio_codec != "copy":
                    for _ in out_audio.encode():
                        pass
            except Exception as exc:
                logger.debug(f"取消时排空编码器：{exc}")
            raise
        return count
