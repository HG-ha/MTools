"""In-process libav 3-stage async producer-consumer frame pipeline for desktop video processors."""

from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
from fractions import Fraction
import os
from math import ceil
from queue import Empty, Full, Queue
import sys
import threading

import numpy as np

from utils import logger


@dataclass
class TimedFrame:
    pixels: np.ndarray
    timestamp: Fraction
    duration: Fraction


def _decoder_device(av, encoder):
    # Windows 下进程内已同时承载 Flutter ANGLE (D3D11) UI 渲染与 ONNX DirectML (D3D12) / CUDA 推理，
    # 若再在进程内启用 PyAV d3d11va/dxva2/cuvid 硬件解码，极易在首次初始化时与图形驱动锁发生跨线程死锁；
    # Windows 统一使用多线程 C 原生软解，将 GPU 队列完整留给超分/插帧推理与编码。
    if sys.platform == "win32":
        return None
    devices = av.codec.hwaccel.hwdevices_available()
    if sys.platform == "darwin":
        candidates = ["videotoolbox"]
    elif encoder and encoder.endswith("_nvenc"):
        candidates = ["cuda"]
    else:
        candidates = ["vaapi"]
    return next((av.codec.hwaccel.HWAccel(name) for name in candidates if name in devices), None)


def _put_interruptible(q: Queue, item, stop_event: threading.Event, err_holder: list | None = None) -> bool:
    while not stop_event.is_set():
        if err_holder and err_holder[0] is not None:
            raise err_holder[0]
        try:
            q.put(item, timeout=0.05)
            return True
        except Full:
            continue
    return False


def _drain_queue(q: Queue) -> None:
    while True:
        try:
            q.get_nowait()
        except Empty:
            break


class _AsyncTransformFrames:
    """Expose BGR arrays and their playback time on the transform thread while forwarding audio events."""

    def __init__(self, first_video, decode_queue: Queue, encode_queue: Queue, decode_sem: threading.BoundedSemaphore,
                 time_base, stop_event: threading.Event, dec_err: list, enc_err: list):
        self._pending_first = first_video
        self._decode_queue = decode_queue
        self._encode_queue = encode_queue
        self._decode_sem = decode_sem
        self.time_base = time_base
        self._stop_event = stop_event
        self._dec_err = dec_err
        self._enc_err = enc_err
        self._eof = False
        self.start_pts = None
        self.timestamp = 0.0
        self.timestamp_fraction = Fraction(0)
        self.duration_fraction = Fraction(0)
        self.timings = deque()

    def __iter__(self):
        return self

    def drain_trailing_events(self):
        while not self._eof and not self._stop_event.is_set():
            if self._dec_err[0] is not None:
                raise self._dec_err[0]
            if self._enc_err[0] is not None:
                raise self._enc_err[0]
            try:
                kind, payload = self._decode_queue.get(timeout=0.05)
            except Empty:
                continue
            if kind == "_eof":
                self._eof = True
                break
            if kind == "video":
                try:
                    self._decode_sem.release()
                except ValueError:
                    pass
                self._pending_first = payload
                break
            self._encode_queue.put((kind, payload))

    def __next__(self):
        if self._pending_first is not None:
            pixels, pts, duration = self._pending_first
            self._pending_first = None
        else:
            if self._eof:
                raise StopIteration
            while True:
                if self._stop_event.is_set():
                    raise StopIteration
                if self._dec_err[0] is not None:
                    raise self._dec_err[0]
                if self._enc_err[0] is not None:
                    raise self._enc_err[0]
                try:
                    kind, payload = self._decode_queue.get(timeout=0.05)
                except Empty:
                    continue
                if kind == "_eof":
                    self._eof = True
                    raise StopIteration
                if kind == "video":
                    try:
                        self._decode_sem.release()
                    except ValueError:
                        pass
                    pixels, pts, duration = payload
                    break
                self._encode_queue.put((kind, payload))

        if self.start_pts is None:
            self.start_pts = pts
        self.timestamp_fraction = (pts - self.start_pts) * self.time_base
        self.timestamp = float(self.timestamp_fraction)
        self.duration_fraction = duration * self.time_base
        self.timings.append((pts, duration))
        return pixels


def _demux_and_decode_events(av, src, video, audio, *, fps, rotation, limit, copy_audio):
    """Demux video and audio on a single owner thread, yielding ordered video/audio events."""
    origin = Fraction(src.start_time or 0, av.time_base)
    video_offset = round(origin / video.time_base)
    audio_offset = round(origin / audio.time_base) if audio else 0
    nominal_duration = max(1, round(1 / (fps * video.time_base)))
    next_pts = video.start_time or 0
    received = 0
    cutoff = None
    pending_audio = deque()
    converter = av.video.reformatter.VideoReformatter()

    def emit_audio(packet):
        if packet.dts is not None:
            packet.dts -= audio_offset
        if packet.pts is not None:
            packet.pts -= audio_offset
        if copy_audio:
            return ("audio_copy", packet)
        return ("audio_samples", list(packet.decode()))

    packets = src.demux(video, audio) if audio else src.demux(video)
    early_audio = deque()

    def decoded_video():
        for packet in packets:
            if packet.stream.index == video.index:
                yield from packet.decode()
            elif packet.size and packet.dts is not None:
                if limit <= 0:
                    early_audio.append(emit_audio(packet))
                else:
                    pending_audio.append(packet)

    decoded = decoded_video()
    frame = next(decoded, None)
    while early_audio:
        yield early_audio.popleft()

    while frame is not None:
        pts = frame.pts if frame.pts is not None else next_pts
        duration = getattr(frame, "duration", None) or nominal_duration
        received += 1
        following = next(decoded, None)
        while early_audio:
            yield early_audio.popleft()
        if following is not None and following.pts is not None and following.pts > pts:
            duration = following.pts - pts
        elif following is None and video.duration is not None:
            stream_end = (video.start_time or 0) + video.duration
            if stream_end > pts:
                duration = stream_end - pts
        next_pts = pts + duration
        cutoff = (next_pts if received == limit else pts) * video.time_base
        while pending_audio and pending_audio[0].dts * audio.time_base < cutoff:
            yield emit_audio(pending_audio.popleft())
        bgr = converter.reformat(frame, format="bgr24")
        plane = bgr.planes[0]
        pixels = np.ndarray((bgr.height, bgr.width, 3), np.uint8,
                            buffer=plane, strides=(plane.line_size, 3, 1))
        if rotation:
            pixels = np.rot90(pixels, rotation // 90)
        yield ("video", (pixels, pts - video_offset, duration))
        if received == limit:
            break
        frame = following

    while early_audio:
        yield early_audio.popleft()

    if limit > 0 and received and audio:
        if received < limit:
            cutoff = next_pts * video.time_base
            while pending_audio and pending_audio[0].dts * audio.time_base < cutoff:
                yield emit_audio(pending_audio.popleft())
        if not pending_audio:
            for packet in packets:
                if packet.stream.index == audio.index and packet.size and packet.dts is not None:
                    if packet.dts * audio.time_base >= cutoff:
                        break
                    yield emit_audio(packet)
    if audio and not copy_audio:
        tail_samples = list(audio.codec_context.decode(None))
        if tail_samples:
            yield ("audio_samples", tail_samples)
        yield ("audio_flush", None)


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
    codec_threads = min(6, max(2, (os.cpu_count() or 4) // 2))
    with ExitStack() as stack:
        try:
            accel = _decoder_device(av, codec) if use_gpu else None
            open_kwargs = {"hwaccel": accel} if accel is not None else {}
            src = stack.enter_context(av.open(str(source), **open_kwargs))
            video = src.streams[stream_index]
            video.thread_type = "SLICE" if accel is not None else "AUTO"
            video.codec_context.thread_count = codec_threads
            audio = next(iter(src.streams.audio), None)
            dst = stack.enter_context(av.open(str(pending), "w"))
            out = dst.add_stream(codec, rate=output_fps or fps)
            out.width, out.height = width, height
            out.codec_context.thread_count = codec_threads
            out.pix_fmt = "yuv444p" if width % 2 or height % 2 else "yuv420p"
            out.codec_context.time_base = Fraction(1, 1_000_000) if output_fps else video.time_base
            if output_fps:
                out.codec_context.max_b_frames = 0
            out.codec_context.sample_aspect_ratio = sar
            out.codec_context.flags |= av.codec.context.Flags.frame_duration
            if "b:v" in opts:
                out.bit_rate = int(opts.pop("b:v"))
            if "q:v" in opts:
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
                    if all(channel.name == "NONE" for channel in layout.channels):
                        layout = {1: "mono", 2: "stereo"}.get(layout.nb_channels, layout)
                    out_audio.layout = layout
                    out_audio.bit_rate = 192_000
            dst.start_encoding()
        except (av.FFmpegError, ValueError, NotImplementedError, TypeError, AttributeError) as exc:
            logger.debug(f"进程内编解码初始化失败，使用 FFmpeg 视频管道：{exc}")
            return None

        stop_event = threading.Event()
        first_ready = threading.Event()
        first_box: list = [None]
        # Bound in-flight uncompressed video frames (10 frames per stage) while allowing tiny audio packets to flow freely
        decode_sem = threading.BoundedSemaphore(10)
        encode_sem = threading.BoundedSemaphore(10)
        decode_queue: Queue = Queue()
        encode_queue: Queue = Queue()
        dec_err: list = [None]
        enc_err: list = [None]
        durations = {}

        def _acquire_interruptible(sem: threading.BoundedSemaphore, err_holder: list | None = None) -> bool:
            while not stop_event.is_set():
                if err_holder and err_holder[0] is not None:
                    raise err_holder[0]
                if sem.acquire(timeout=0.05):
                    return True
            return False

        def _decoder_loop():
            # 始终在单一固定解码线程内完整消费 AVFormatContext / AVCodecContext，严禁跨线程切换解码上下文
            event_iter = None
            try:
                event_iter = _demux_and_decode_events(
                    av, src, video, audio,
                    fps=fps, rotation=rotation, limit=max_frames,
                    copy_audio=audio_codec == "copy",
                )
                for kind, payload in event_iter:
                    if stop_event.is_set():
                        break
                    if not first_ready.is_set():
                        if kind == "video":
                            first_box[0] = payload
                            first_ready.set()
                            continue
                        encode_queue.put((kind, payload))
                        continue
                    if kind == "video":
                        if not _acquire_interruptible(decode_sem):
                            break
                    if stop_event.is_set():
                        break
                    decode_queue.put((kind, payload))
                decode_queue.put(("_eof", None))
            except BaseException as exc:
                dec_err[0] = exc
                decode_queue.put(("_eof", None))
            finally:
                first_ready.set()
                if event_iter is not None:
                    try:
                        event_iter.close()
                    except Exception:
                        pass

        def mux_video(packets):
            for packet in packets:
                if packet.pts is not None and packet.time_base is not None:
                    duration = durations.pop(packet.pts * packet.time_base, None)
                    if duration is not None:
                        packet.duration = max(1, round(duration / packet.time_base))
                dst.mux(packet)

        def _encoder_loop():
            try:
                while not stop_event.is_set():
                    try:
                        kind, payload = encode_queue.get(timeout=0.05)
                    except Empty:
                        continue
                    if kind == "_flush":
                        mux_video(out.encode())
                        return
                    if kind == "audio_copy":
                        payload.stream = out_audio
                        dst.mux(payload)
                    elif kind == "audio_samples":
                        for samples in payload:
                            for pkt in out_audio.encode(samples):
                                dst.mux(pkt)
                    elif kind == "audio_flush":
                        for pkt in out_audio.encode():
                            dst.mux(pkt)
                    elif kind == "video":
                        try:
                            pixels, pts_val, dur_val, tb_val = payload
                            result = av.VideoFrame.from_ndarray(pixels, format="bgr24")
                            result.time_base = tb_val
                            result.pts = pts_val
                            if hasattr(result, "duration"):
                                result.duration = dur_val
                            encoder_tick = out.codec_context.time_base
                            pts_key = round(result.pts * result.time_base / encoder_tick) * encoder_tick
                            durations[pts_key] = dur_val * result.time_base
                            mux_video(out.encode(result))
                        finally:
                            try:
                                encode_sem.release()
                            except ValueError:
                                pass
            except BaseException as exc:
                enc_err[0] = exc
                stop_event.set()

        decoder_thread = threading.Thread(target=_decoder_loop, name="video-native-decode", daemon=True)
        decoder_thread.start()
        first_ready.wait()
        if dec_err[0] is not None:
            stop_event.set()
            decoder_thread.join(timeout=2.0)
            if isinstance(dec_err[0], (av.FFmpegError, NotImplementedError)):
                logger.debug(f"进程内首帧解码失败，回退 FFmpeg 视频管道：{dec_err[0]}")
                return None
            raise dec_err[0]
        first_video = first_box[0]
        if first_video is None:
            stop_event.set()
            decoder_thread.join(timeout=2.0)
            raise ValueError("未处理到任何视频帧")

        encoder_thread = threading.Thread(target=_encoder_loop, name="video-native-encode", daemon=True)
        encoder_thread.start()

        frames = _AsyncTransformFrames(
            first_video, decode_queue, encode_queue, decode_sem, video.time_base,
            stop_event, dec_err, enc_err,
        )
        transformed_frames = iter(transform(frames, output_fps or float(fps)))
        if hasattr(transformed_frames, "close"):
            stack.callback(transformed_frames.close)

        count = 0
        saw_timed = False
        try:
            for transformed in transformed_frames:
                if dec_err[0] is not None:
                    raise dec_err[0]
                if enc_err[0] is not None:
                    raise enc_err[0]
                timed = isinstance(transformed, TimedFrame)
                if timed:
                    saw_timed = True
                pixels = transformed.pixels if timed else transformed
                if pixels.dtype != np.uint8 or pixels.shape != (height, width, 3):
                    raise ValueError("处理后的帧尺寸或格式错误")
                if not timed and not frames.timings:
                    raise ValueError("处理后的帧数超过输入帧数")
                if pixels.strides[0] < width * 3 or pixels.strides[1:] != (3, 1):
                    pixels = np.ascontiguousarray(pixels)
                if timed:
                    tb_val = out.codec_context.time_base
                    start = frames.start_pts * video.time_base
                    pts_val = round((start + transformed.timestamp) / tb_val)
                    dur_val = max(1, round(transformed.duration / tb_val))
                    frames.timings.clear()
                else:
                    pts_val, dur_val = frames.timings.popleft()
                    tb_val = video.time_base
                if not _acquire_interruptible(encode_sem, enc_err):
                    break
                encode_queue.put(("video", (pixels, pts_val, dur_val, tb_val)))
                count += 1
                if progress:
                    progress(count, total)

            frames.drain_trailing_events()
            if dec_err[0] is not None:
                raise dec_err[0]
            if enc_err[0] is not None:
                raise enc_err[0]
            if not count or (not saw_timed and frames.timings) or next(frames, None) is not None:
                raise ValueError("处理后的帧数与输入不一致")
            if output_fps and count != ceil((frames.timestamp_fraction + frames.duration_fraction) * output_fps):
                raise ValueError("插帧输出帧数与源时间轴不一致")
            encode_queue.put(("_flush", None))
            decoder_thread.join()
            encoder_thread.join()
            if dec_err[0] is not None:
                raise dec_err[0]
            if enc_err[0] is not None:
                raise enc_err[0]
        except BaseException:
            # 先在当前线程关闭 transform 生成器（此时底层容器尚未关闭），再停掉编解码线程并排空编码器。
            stop_event.set()
            _drain_queue(decode_queue)
            _drain_queue(encode_queue)
            if hasattr(transformed_frames, "close"):
                transformed_frames.close()
            decoder_thread.join(timeout=5.0)
            encoder_thread.join(timeout=5.0)
            if not encoder_thread.is_alive():
                try:
                    for _ in out.encode():
                        pass
                    if out_audio is not None and audio_codec != "copy":
                        for _ in out_audio.encode():
                            pass
                except Exception as exc:
                    logger.debug(f"取消或异常时排空编码器：{exc}")
            raise
        return count
