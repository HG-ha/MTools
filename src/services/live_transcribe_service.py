# -*- coding: utf-8 -*-
"""实时麦克风语音转写与会议纪要服务（纯 Python，复用现有 FFmpeg 与 SpeechRecognitionService）。

核心能力：
- 跨平台枚举音频输入设备（macOS `avfoundation`、Windows `dshow`、Linux `pulse`/`alsa`）
- 实时 FFmpeg 16kHz 单声道 PCM 采集子进程 + NumPy RMS 能量 VAD 断句
- 后台队列调用 `transcribe_pcm_fn`（默认复用已加载的 `SpeechRecognitionService`）
- 支持暂停/恢复/停止、可选 WAV 同步录音、生命周期自动回收（`AppLifecycleRegistry`）
- SRT / Markdown 导出与摘要/待办提取（支持可选 LLM 回调及确定性中文/英文启发式回退）
"""

from __future__ import annotations

import json
import queue
import re
import subprocess
import sys
import threading
import time
import wave
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import numpy as np

from utils.lifecycle import AppLifecycleRegistry
from utils.logger import logger


def _format_hms(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def _format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000.0)))
    h, rem = divmod(ms_total, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


@dataclass
class TranscriptSegment:
    """单条带时间戳的实时转写分段。"""

    index: int
    start_sec: float
    end_sec: float
    text: str
    timestamp_str: str = ""

    def __post_init__(self) -> None:
        if not self.timestamp_str:
            self.timestamp_str = _format_hms(self.start_sec)


def format_srt(segments: Sequence[TranscriptSegment]) -> str:
    """将转写分段列表格式化为标准 SRT 字幕文本。"""
    blocks: List[str] = []
    for idx, seg in enumerate(segments, start=1):
        txt = (seg.text or "").strip()
        if not txt:
            continue
        start_s = max(0.0, float(seg.start_sec))
        end_s = max(start_s + 0.2, float(seg.end_sec))
        blocks.append(
            f"{idx}\n"
            f"{_format_srt_time(start_s)} --> {_format_srt_time(end_s)}\n"
            f"{txt}\n"
        )
    return "\n".join(blocks).strip() + ("\n" if blocks else "")


def format_markdown(
    segments: Sequence[TranscriptSegment],
    *,
    title: str = "实时转写记录",
    summary: Optional[Dict[str, Any]] = None,
) -> str:
    """将转写分段及可选摘要/待办输出为结构化 Markdown 文档。"""
    lines: List[str] = [f"# {title.strip() or '实时转写记录'}", ""]
    if summary:
        if isinstance(summary, str):
            sum_text = summary.strip()
            if sum_text:
                lines.extend(["## 会议摘要", "", sum_text, ""])
        else:
            sum_text = str(summary.get("summary") or "").strip()
            if sum_text:
                lines.extend(["## 会议摘要", "", sum_text, ""])
            key_points = summary.get("key_points") or []
            if key_points:
                lines.extend(["## 关键要点", ""])
                for pt in key_points:
                    lines.append(f"- {pt}")
                lines.append("")
            todos = summary.get("todos") or []
            if todos:
                lines.extend(["## 待办事项", ""])
                for todo in todos:
                    lines.append(f"- [ ] {todo}")
                lines.append("")

    lines.extend(["## 转写全文", ""])
    if not segments:
        lines.append("_暂无转写内容_")
    else:
        for seg in segments:
            ts = seg.timestamp_str or _format_hms(seg.start_sec)
            lines.append(f"- **[{ts}]** {seg.text.strip()}")
    return "\n".join(lines).rstrip() + "\n"


_TODO_PATTERN = re.compile(
    r"(?:待办|行动项|需要|记得|务必|负责|跟进|安排|确认|提交|完成|明天|后天|下周|本周|下月|"
    r"\b(?:TODO|FIXME|action item|follow up|will send|need to|please|deadline|by tomorrow|next week)\b)",
    re.IGNORECASE,
)


def _split_sentences(text: str) -> List[str]:
    parts = re.split(r"(?<=[。！？!?；;\n])", text or "")
    out: List[str] = []
    for raw in parts:
        clean = raw.strip(" \t\r\n-•·")
        if len(clean) >= 4:
            out.append(clean)
    return out


def extract_summary_and_todos(
    segments: Sequence[TranscriptSegment],
    *,
    llm_fn: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """从转写文本中提炼摘要、关键要点与待办事项（优先使用 llm_fn，否则启发式提取）。"""
    full_text = "\n".join(seg.text.strip() for seg in segments if (seg.text or "").strip()).strip()
    if not full_text:
        return {"summary": "", "todos": [], "key_points": []}

    if callable(llm_fn):
        try:
            resp = llm_fn(full_text)
            if isinstance(resp, dict):
                return {
                    "summary": str(resp.get("summary") or "").strip(),
                    "todos": [str(x).strip() for x in (resp.get("todos") or []) if str(x).strip()],
                    "key_points": [str(x).strip() for x in (resp.get("key_points") or []) if str(x).strip()],
                }
            if isinstance(resp, str) and resp.strip():
                stripped = resp.strip()
                m_json = re.search(r"\{[\s\S]*\}", stripped)
                if m_json:
                    try:
                        parsed = json.loads(m_json.group(0))
                        if isinstance(parsed, dict):
                            return {
                                "summary": str(parsed.get("summary") or "").strip(),
                                "todos": [str(x).strip() for x in (parsed.get("todos") or []) if str(x).strip()],
                                "key_points": [str(x).strip() for x in (parsed.get("key_points") or []) if str(x).strip()],
                            }
                    except json.JSONDecodeError:
                        pass
                return {"summary": stripped, "todos": [], "key_points": []}
        except Exception as exc:
            logger.debug(f"LLM 会议摘要调用失败，回退本地启发式提取: {exc}")

    # 确定性启发式提取
    sentences = _split_sentences(full_text)
    if not sentences:
        sentences = [full_text]

    todos: List[str] = []
    seen_todos: set[str] = set()
    for sent in sentences:
        if _TODO_PATTERN.search(sent):
            key = sent.lower()
            if key not in seen_todos:
                seen_todos.add(key)
                todos.append(sent)
                if len(todos) >= 8:
                    break

    # 关键要点：优先挑选含数字、时间、结论词或信息量适中的句子
    scored: List[Tuple[float, int, str]] = []
    cue_re = re.compile(r"(?:总结|结论|重点|决定|核心|目标|问题|方案|计划|关键|主要|\d+%|第[一二三四五])")
    for idx, sent in enumerate(sentences):
        sc = 0.0
        if cue_re.search(sent):
            sc += 2.0
        if 10 <= len(sent) <= 90:
            sc += 1.0
        if idx == 0:
            sc += 0.5
        scored.append((sc, idx, sent))
    scored.sort(key=lambda x: (-x[0], x[1]))
    top_kp = sorted(scored[: min(5, len(scored))], key=lambda x: x[1])
    key_points = [x[2] for x in top_kp]

    # 摘要：取前 2~3 条高权重关键句拼合，长度控制在 ~220 字
    summary_parts: List[str] = []
    total_len = 0
    for kp in key_points:
        if total_len + len(kp) > 220 and summary_parts:
            break
        summary_parts.append(kp)
        total_len += len(kp)
    summary_text = "".join(summary_parts) if all(ord(c) > 127 or c in "，。！？、" for s in summary_parts for c in s[:1]) else " ".join(summary_parts)

    return {
        "summary": summary_text.strip(),
        "todos": todos,
        "key_points": key_points,
    }


def _resolve_ffmpeg_bin(ffmpeg_path: Optional[str] = None, ffmpeg_service: Any = None) -> str:
    if ffmpeg_path:
        return str(ffmpeg_path)
    if ffmpeg_service is not None and hasattr(ffmpeg_service, "get_ffmpeg_path"):
        found = ffmpeg_service.get_ffmpeg_path()
        if found:
            return str(found)
    return "ffmpeg"


def _decode_bytes(raw: Optional[bytes]) -> str:
    if not raw:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def list_audio_input_devices(ffmpeg_path: Optional[str] = None) -> List[Dict[str, str]]:
    """枚举本机音频输入设备（返回 `[{'id': ..., 'name': ..., 'backend': ...}, ...]`）。"""
    ff = _resolve_ffmpeg_bin(ffmpeg_path)
    cflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    devices: List[Dict[str, str]] = []

    try:
        if sys.platform == "darwin":
            proc = subprocess.run(
                [ff, "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=8,
                check=False,
            )
            output = _decode_bytes(proc.stderr) + "\n" + _decode_bytes(proc.stdout)
            in_audio = False
            for line in output.splitlines():
                if "AVFoundation audio devices" in line:
                    in_audio = True
                    continue
                if "AVFoundation video devices" in line:
                    in_audio = False
                    continue
                if in_audio:
                    m = re.search(r"\[(\d+)\]\s+(.+)$", line)
                    if m:
                        devices.append({
                            "id": m.group(1).strip(),
                            "name": m.group(2).strip(),
                            "backend": "avfoundation",
                        })
        elif sys.platform == "win32":
            proc = subprocess.run(
                [ff, "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=8,
                check=False,
                creationflags=cflags,
            )
            output = _decode_bytes(proc.stderr) + "\n" + _decode_bytes(proc.stdout)
            in_audio = False
            for line in output.splitlines():
                if "DirectShow audio devices" in line:
                    in_audio = True
                    continue
                if "DirectShow video devices" in line:
                    in_audio = False
                    continue
                m = re.search(r'"([^"]+)"\s*\(audio\)', line)
                if m:
                    name = m.group(1).strip()
                    devices.append({"id": name, "name": name, "backend": "dshow"})
                elif in_audio:
                    m2 = re.search(r'"([^"]+)"', line)
                    if m2 and "Alternative name" not in line:
                        name = m2.group(1).strip()
                        devices.append({"id": name, "name": name, "backend": "dshow"})
        else:
            # Linux: 优先 pulseaudio (pactl)，回退 ALSA (arecord)
            try:
                proc = subprocess.run(
                    ["pactl", "list", "short", "sources"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                for line in _decode_bytes(proc.stdout).splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 2 and ".monitor" not in parts[1]:
                        devices.append({"id": parts[1], "name": parts[1], "backend": "pulse"})
            except FileNotFoundError:
                pass
            if not devices:
                try:
                    proc = subprocess.run(
                        ["arecord", "-l"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        timeout=5,
                        check=False,
                    )
                    for line in _decode_bytes(proc.stdout).splitlines():
                        m = re.search(r"card\s+(\d+):\s*([^,]+),\s*device\s+(\d+):\s*(.+)", line)
                        if m:
                            dev_id = f"hw:{m.group(1)},{m.group(3)}"
                            dev_name = f"{m.group(2).strip()} - {m.group(4).strip()}"
                            devices.append({"id": dev_id, "name": dev_name, "backend": "alsa"})
                except FileNotFoundError:
                    pass
    except Exception as exc:
        logger.debug(f"枚举音频输入设备失败: {exc}")

    return devices


class LiveTranscribeService:
    """实时 FFmpeg 采集 + RMS 静音门 VAD 分段 + 后台队列语音转写服务。"""

    def __init__(
        self,
        *,
        ffmpeg_service: Any = None,
        speech_service: Any = None,
        ffmpeg_path: Optional[str] = None,
        transcribe_pcm_fn: Optional[Callable[[np.ndarray], str]] = None,
        sample_rate: int = 16000,
        rms_threshold: float = 0.012,
        silence_sec: float = 0.8,
        min_speech_sec: float = 0.45,
        max_chunk_sec: float = 18.0,
        on_segment: Optional[Callable[[TranscriptSegment], Any]] = None,
        on_level: Optional[Callable[[float], Any]] = None,
        on_status: Optional[Callable[[str], Any]] = None,
        on_error: Optional[Callable[[str], Any]] = None,
        lifecycle_key: str = "live_transcribe_service",
    ) -> None:
        self.ffmpeg_service = ffmpeg_service
        self.speech_service = speech_service
        self._ffmpeg_path = ffmpeg_path
        self._transcribe_pcm_fn = transcribe_pcm_fn
        self.sample_rate = max(8000, int(sample_rate))
        self.rms_threshold = max(0.0005, float(rms_threshold))
        self.silence_sec = max(0.2, float(silence_sec))
        self.min_speech_sec = max(0.15, float(min_speech_sec))
        self.max_chunk_sec = max(2.0, float(max_chunk_sec))
        self.on_segment = on_segment
        self.on_level = on_level
        self.on_status = on_status
        self.on_error = on_error
        self._lifecycle_key = lifecycle_key

        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._capture_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._stderr_tail: deque[str] = deque(maxlen=100)
        self._chunk_queue: queue.Queue = queue.Queue()
        self._stop_event = threading.Event()
        self._running = False
        self._paused = False
        self._wav_writer: Optional[wave.Wave_write] = None
        self._segments: List[TranscriptSegment] = []

        # VAD 分段状态
        self._vad_buffer: List[np.ndarray] = []
        self._vad_samples: int = 0
        self._speech_start_sec: float = 0.0
        self._silence_samples: int = 0
        self._in_speech: bool = False
        self._total_samples: int = 0
        self._start_wall_ts: float = 0.0

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def segments(self) -> List[TranscriptSegment]:
        with self._lock:
            return list(self._segments)

    def get_elapsed_sec(self) -> float:
        if self._total_samples > 0:
            return self._total_samples / float(self.sample_rate)
        if self._running and self._start_wall_ts > 0:
            return max(0.0, time.monotonic() - self._start_wall_ts)
        return 0.0

    def clear(self) -> None:
        with self._lock:
            self._segments.clear()
            self._reset_vad_locked()
            self._total_samples = 0

    def _reset_vad_locked(self) -> None:
        self._vad_buffer.clear()
        self._vad_samples = 0
        self._silence_samples = 0
        self._in_speech = False
        self._speech_start_sec = 0.0

    def _emit_status(self, msg: str) -> None:
        if callable(self.on_status):
            try:
                self.on_status(msg)
            except Exception:
                pass

    def _emit_error(self, msg: str) -> None:
        if callable(self.on_error):
            try:
                self.on_error(msg)
            except Exception:
                pass

    def _default_transcribe(self, pcm_f32: np.ndarray) -> str:
        if callable(self._transcribe_pcm_fn):
            return str(self._transcribe_pcm_fn(pcm_f32) or "").strip()
        svc = self.speech_service
        if svc is None or getattr(svc, "recognizer", None) is None:
            return ""
        text = svc._recognize_audio_chunk(pcm_f32)
        if hasattr(svc, "should_add_punctuation") and svc.should_add_punctuation() and text:
            text = svc.add_punctuation(text)
        return str(text or "").strip()

    def _build_ffmpeg_cmd(self, device_id: str, backend: Optional[str] = None) -> List[str]:
        ff = _resolve_ffmpeg_bin(self._ffmpeg_path, self.ffmpeg_service)
        dev = str(device_id or "").strip()
        if sys.platform == "darwin":
            src_arg = f":{dev}" if dev else ":default"
            in_args = ["-f", "avfoundation", "-i", src_arg]
        elif sys.platform == "win32":
            src_arg = f"audio={dev}" if dev else "audio=default"
            in_args = ["-f", "dshow", "-i", src_arg]
        else:
            b = backend or ("alsa" if dev.startswith("hw:") else "pulse")
            in_args = ["-f", b, "-i", dev or "default"]

        return [
            ff,
            "-nostdin",
            "-hide_banner",
            "-loglevel", "error",
            *in_args,
            "-vn",
            "-ac", "1",
            "-ar", str(self.sample_rate),
            "-f", "s16le",
            "pipe:1",
        ]

    def _flush_vad_locked(self) -> None:
        if not self._vad_buffer or self._vad_samples <= 0:
            self._reset_vad_locked()
            return
        min_samples = int(self.min_speech_sec * self.sample_rate)
        if self._vad_samples >= min_samples:
            chunk = np.concatenate(self._vad_buffer, axis=0)
            start_s = self._speech_start_sec
            end_s = start_s + (len(chunk) / float(self.sample_rate))
            self._chunk_queue.put((chunk, start_s, end_s))
        self._reset_vad_locked()

    def feed_pcm_bytes(self, pcm_bytes: bytes) -> None:
        """向 VAD 管线输入 16kHz 单声道 s16le PCM 字节流（既供采集线程使用，也可用于单元测试）。"""
        if not pcm_bytes:
            return
        # 确保 2 字节对齐
        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if usable <= 0:
            return
        raw = pcm_bytes[:usable]
        samples_i16 = np.frombuffer(raw, dtype=np.int16)
        samples_f32 = samples_i16.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(samples_f32 * samples_f32))) if samples_f32.size else 0.0

        if callable(self.on_level):
            try:
                level = min(1.0, rms * 6.0)
                self.on_level(level)
            except Exception:
                pass

        with self._lock:
            if self._paused:
                return
            if self._wav_writer is not None:
                try:
                    self._wav_writer.writeframes(raw)
                except Exception as exc:
                    logger.debug(f"写入同步录音 WAV 失败: {exc}")

            chunk_start_s = self._total_samples / float(self.sample_rate)
            self._total_samples += int(samples_f32.size)
            is_voiced = rms >= self.rms_threshold
            max_samples = int(self.max_chunk_sec * self.sample_rate)
            silence_limit = int(self.silence_sec * self.sample_rate)

            if is_voiced:
                if not self._in_speech:
                    self._in_speech = True
                    self._speech_start_sec = chunk_start_s
                self._vad_buffer.append(samples_f32)
                self._vad_samples += int(samples_f32.size)
                self._silence_samples = 0
                if self._vad_samples >= max_samples:
                    self._flush_vad_locked()
            elif self._in_speech:
                self._vad_buffer.append(samples_f32)
                self._vad_samples += int(samples_f32.size)
                self._silence_samples += int(samples_f32.size)
                if self._silence_samples >= silence_limit or self._vad_samples >= max_samples:
                    self._flush_vad_locked()

    def _worker_loop(self) -> None:
        while True:
            try:
                item = self._chunk_queue.get(timeout=0.2)
            except queue.Empty:
                if self._stop_event.is_set() and self._chunk_queue.empty():
                    break
                continue
            if item is None:
                self._chunk_queue.task_done()
                break
            chunk, start_s, end_s = item
            try:
                text = self._default_transcribe(chunk)
                if text and text != "[未识别到语音内容]":
                    with self._lock:
                        seg = TranscriptSegment(
                            index=len(self._segments) + 1,
                            start_sec=round(start_s, 2),
                            end_sec=round(end_s, 2),
                            text=text,
                        )
                        self._segments.append(seg)
                    if callable(self.on_segment):
                        try:
                            self.on_segment(seg)
                        except Exception:
                            pass
            except Exception as exc:
                logger.warning(f"实时转写片段识别失败: {exc}")
                self._emit_error(f"识别失败: {exc}")
            finally:
                self._chunk_queue.task_done()

    def _drain_stderr_loop(self, proc: subprocess.Popen) -> None:
        pipe = proc.stderr
        if pipe is None:
            return
        try:
            for raw_line in iter(pipe.readline, b""):
                line = _decode_bytes(raw_line).strip()
                if line:
                    self._stderr_tail.append(line)
        except Exception:
            pass

    def _capture_loop(self, proc: subprocess.Popen) -> None:
        # 每次读取约 100ms 的 16kHz s16le 音频 = 3200 bytes
        read_size = max(640, int(self.sample_rate * 0.1) * 2)
        try:
            stdout = proc.stdout
            while not self._stop_event.is_set():
                if stdout is None:
                    break
                data = stdout.read(read_size)
                if not data:
                    break
                self.feed_pcm_bytes(data)
        except Exception as exc:
            if not self._stop_event.is_set():
                self._emit_error(f"音频采集异常: {exc}")
        finally:
            rc = proc.poll()
            if rc not in (None, 0) and not self._stop_event.is_set():
                err_th = self._stderr_thread
                if err_th is not None and err_th is not threading.current_thread():
                    err_th.join(timeout=0.5)
                err_txt = "\n".join(self._stderr_tail).strip()
                self._emit_error(err_txt or f"FFmpeg 采集进程退出（代码 {rc}）")

    def start(
        self,
        device_id: str = "0",
        *,
        backend: Optional[str] = None,
        record_wav_path: Optional[Path | str] = None,
        reset_segments: bool = True,
    ) -> None:
        """启动实时麦克风采集与转写会话。"""
        with self._lock:
            if self._running:
                return
            if reset_segments:
                self._segments.clear()
                self._total_samples = 0
            self._reset_vad_locked()
            self._stop_event.clear()
            self._paused = False
            self._start_wall_ts = time.monotonic()

            # 打开可选同步录音 WAV
            if record_wav_path is not None:
                wav_p = Path(record_wav_path)
                wav_p.parent.mkdir(parents=True, exist_ok=True)
                wf = wave.open(str(wav_p), "wb")
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.sample_rate)
                self._wav_writer = wf
            else:
                self._wav_writer = None

            cmd = self._build_ffmpeg_cmd(device_id, backend=backend)
            cflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            self._stderr_tail.clear()
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                    creationflags=cflags,
                )
            except Exception as exc:
                if self._wav_writer is not None:
                    try:
                        self._wav_writer.close()
                    except Exception:
                        pass
                    self._wav_writer = None
                raise RuntimeError(f"无法启动 FFmpeg 录音进程: {exc}") from exc

            self._proc = proc
            self._running = True

            self._worker_thread = threading.Thread(
                target=self._worker_loop, name="LiveTranscribeWorker", daemon=True
            )
            self._stderr_thread = threading.Thread(
                target=self._drain_stderr_loop, args=(proc,), name="LiveTranscribeStderr", daemon=True
            )
            self._capture_thread = threading.Thread(
                target=self._capture_loop, args=(proc,), name="LiveTranscribeCapture", daemon=True
            )
            self._worker_thread.start()
            self._stderr_thread.start()
            self._capture_thread.start()

            AppLifecycleRegistry.register(self._lifecycle_key, self.stop)
        self._emit_status("正在聆听…")

    def pause(self) -> None:
        with self._lock:
            if not self._running or self._paused:
                return
            self._paused = True
            self._flush_vad_locked()
        self._emit_status("已暂停")

    def resume(self) -> None:
        with self._lock:
            if not self._running or not self._paused:
                return
            self._paused = False
        self._emit_status("正在聆听…")

    def flush_pending(self, timeout_sec: float = 10.0) -> List[TranscriptSegment]:
        """将当前 VAD 缓冲中未完结的语音段刷新入队并等待后台转写完成（适合测试与收尾）。"""
        with self._lock:
            self._flush_vad_locked()
            need_temp_worker = self._worker_thread is None or not self._worker_thread.is_alive()
        if need_temp_worker and not self._chunk_queue.empty():
            self._stop_event.set()
            self._worker_loop()
            self._stop_event.clear()
        else:
            end_ts = time.monotonic() + max(0.2, float(timeout_sec))
            while (not self._chunk_queue.empty() or self._chunk_queue.unfinished_tasks > 0) and time.monotonic() < end_ts:
                time.sleep(0.05)
        return self.segments

    def stop(self) -> List[TranscriptSegment]:
        """停止采集、刷完剩余缓冲、回收子进程与 WAV 文件，返回全部转写分段。"""
        with self._lock:
            proc = self._proc
            cap_th = self._capture_thread
            err_th = self._stderr_thread
            wrk_th = self._worker_thread
            wav_w = self._wav_writer
            self._proc = None
            self._capture_thread = None
            self._stderr_thread = None
            self._worker_thread = None
            self._wav_writer = None
            self._running = False
            self._paused = False
            self._stop_event.set()
            self._flush_vad_locked()

        AppLifecycleRegistry.unregister(self._lifecycle_key)

        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass

        if cap_th is not None and cap_th is not threading.current_thread():
            cap_th.join(timeout=2.0)

        if err_th is not None and err_th is not threading.current_thread():
            err_th.join(timeout=1.0)

        if proc is not None and proc.stderr is not None:
            try:
                proc.stderr.close()
            except Exception:
                pass

        if wrk_th is not None and wrk_th is not threading.current_thread():
            self._chunk_queue.put(None)
            wrk_th.join(timeout=5.0)

        if wav_w is not None:
            try:
                wav_w.close()
            except Exception:
                pass

        self._emit_status("已停止")
        return self.segments
