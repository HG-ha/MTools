# -*- coding: utf-8 -*-
"""内联音视频原生进度条播放器组件（支持实时拖拽跳转、播放/暂停、音画同步与全局互斥播放）。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft


def _fmt_media_time(seconds: float) -> str:
    sec = max(0.0, float(seconds or 0.0))
    mins = int(sec // 60)
    rem = sec - mins * 60
    if mins >= 60:
        hrs = mins // 60
        mins = mins % 60
        return f"{hrs:02d}:{mins:02d}:{int(rem):02d}"
    return f"{mins:02d}:{rem:04.1f}"


def _probe_wav_or_media_duration(path: Path, fallback: float = 0.0) -> float:
    if not path.is_file():
        return max(0.0, fallback)
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                fr = wf.getframerate()
                if fr > 0:
                    return round(wf.getnframes() / float(fr), 3)
        except Exception:
            pass
    return max(0.0, fallback)


def _find_ffmpeg_binary() -> Optional[str]:
    hit = shutil.which("ffmpeg")
    if hit:
        return hit
    for cand in (
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    # 检查 MTools 扩展目录
    try:
        from services import ConfigService

        ext_root = Path(ConfigService().get_data_dir()) / "tools" / "ffmpeg"
        for sub in (ext_root / "bin" / "ffmpeg", ext_root / "ffmpeg", ext_root / "bin" / "ffmpeg.exe", ext_root / "ffmpeg.exe"):
            if sub.is_file():
                return str(sub)
    except Exception:
        pass
    return None


def _inline_audio_cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "mtools_inline_audio_cache"


def cleanup_inline_audio_cache_for_media(media_path: str | Path, *, max_entries: int = 80) -> None:
    """删除被移除媒体文件对应的内联音频转码缓存，并限制缓存目录最大条目数。"""
    cache_dir = _inline_audio_cache_dir()
    if not cache_dir.is_dir():
        return
    try:
        mp = Path(media_path)
        if mp.exists():
            st = mp.stat()
            key = hashlib.sha1(f"{mp.resolve()}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8")).hexdigest()[:16]
            for suf in (".wav", ".empty"):
                (cache_dir / f"aud_{key}{suf}").unlink(missing_ok=True)
    except Exception:
        pass
    try:
        files = sorted((p for p in cache_dir.iterdir() if p.is_file()), key=lambda x: x.stat().st_mtime)
        for stale in files[:-max_entries]:
            stale.unlink(missing_ok=True)
    except Exception:
        pass


def _extract_cached_wav(media_path: Path) -> Optional[Path]:
    """将 NSSound/MCI 不能直接解码的音频或视频音轨转为临时缓存 24kHz WAV（无音轨时返回 None）。"""
    ffmpeg_bin = _find_ffmpeg_binary()
    if not ffmpeg_bin or not media_path.is_file():
        return None
    try:
        st = media_path.stat()
        key = hashlib.sha1(f"{media_path.resolve()}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8")).hexdigest()[:16]
    except OSError:
        return None
    cache_dir = _inline_audio_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_wav = cache_dir / f"aud_{key}.wav"
    no_aud_flag = cache_dir / f"aud_{key}.empty"
    if out_wav.is_file() and out_wav.stat().st_size > 128:
        return out_wav
    if no_aud_flag.is_file():
        return None
    try:
        res = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(media_path),
                "-vn",
                "-ac",
                "2",
                "-ar",
                "24000",
                "-c:a",
                "pcm_s16le",
                str(out_wav),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 256:
            try:
                files = sorted((p for p in cache_dir.iterdir() if p.is_file()), key=lambda x: x.stat().st_mtime)
                for stale in files[:-80]:
                    stale.unlink(missing_ok=True)
            except Exception:
                pass
            return out_wav
        out_wav.unlink(missing_ok=True)
        no_aud_flag.write_text("0", encoding="utf-8")
    except Exception:
        out_wav.unlink(missing_ok=True)
    return None


class _InlineMediaHub:
    """管理全局所有内联音视频播放实例，保证同一时刻最多一个声音在播放并支持统一释放。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: dict[str, tuple[Callable[[], None], Callable[[], None]]] = {}
        self._active_id: Optional[str] = None

    def register(self, slot_id: str, pause_cb: Callable[[], None], release_cb: Callable[[], None]) -> None:
        with self._lock:
            self._slots[slot_id] = (pause_cb, release_cb)

    def unregister(self, slot_id: str) -> None:
        with self._lock:
            self._slots.pop(slot_id, None)
            if self._active_id == slot_id:
                self._active_id = None

    def activate(self, slot_id: str) -> None:
        old_pause: Optional[Callable[[], None]] = None
        with self._lock:
            if self._active_id and self._active_id != slot_id:
                pair = self._slots.get(self._active_id)
                if pair is not None:
                    old_pause = pair[0]
            self._active_id = slot_id
        if old_pause is not None:
            try:
                old_pause()
            except Exception:
                pass

    def stop_all(self) -> None:
        with self._lock:
            callbacks = [pair[1] for pair in self._slots.values()]
            self._slots.clear()
            self._active_id = None
        for cb in callbacks:
            try:
                cb()
            except Exception:
                pass


MEDIA_PLAYER_HUB = _InlineMediaHub()


def stop_all_inline_media_players() -> None:
    """停止并释放全部内联音视频播放器实例（切换会话或离开页面时调用）。"""
    MEDIA_PLAYER_HUB.stop_all()


class NativeAudioController:
    """跨平台零外部依赖原生音频播放/暂停/毫秒级拖拽跳转控制器。

    - macOS: PyObjC AppKit.NSSound（原生支持 WAV/MP3/M4A/AAC/AIFF，FLAC/视频音轨自动透明缓存为 WAV）
    - Windows: winmm.dll MCI 接口（原生支持播放、暂停、毫秒跳转与进度读取）
    - Linux/其他: ffplay 进程跳转回退
    """

    _VIDEO_OR_TRANSCODE_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flac", ".ogg"}

    def __init__(self, media_path: str | Path, fallback_duration: float = 0.0) -> None:
        self._src_path = Path(str(media_path))
        self._play_path: Optional[Path] = None
        self._backend: str = "none"
        self._ns_sound: Any = None
        self._mci_alias: str = ""
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._duration: float = _probe_wav_or_media_duration(self._src_path, fallback=fallback_duration)
        self._playing: bool = False
        self._paused: bool = False
        self._pos_sec: float = 0.0
        self._play_started_wall: float = 0.0
        self._play_started_pos: float = 0.0
        self._init_attempted: bool = False
        self._lock = threading.Lock()

    def _ensure_loaded_locked(self) -> bool:
        if self._init_attempted:
            return self._backend != "none"
        self._init_attempted = True
        if not self._src_path.is_file():
            return False

        cand = self._src_path
        if cand.suffix.lower() in self._VIDEO_OR_TRANSCODE_EXTS:
            wav_p = _extract_cached_wav(cand)
            if wav_p is None:
                return False
            cand = wav_p

        if sys.platform == "darwin":
            try:
                from AppKit import NSSound

                snd = NSSound.alloc().initWithContentsOfFile_byReference_(str(cand), True)
                if snd is None and cand == self._src_path:
                    wav_p = _extract_cached_wav(self._src_path)
                    if wav_p is not None:
                        cand = wav_p
                        snd = NSSound.alloc().initWithContentsOfFile_byReference_(str(cand), True)
                if snd is not None:
                    self._ns_sound = snd
                    self._play_path = cand
                    self._backend = "nssound"
                    dur = float(snd.duration() or 0.0)
                    if dur > 0:
                        self._duration = dur
                    return True
            except Exception:
                pass

        if sys.platform == "win32":
            if self._init_mci_locked(cand):
                return True
            if cand == self._src_path:
                wav_p = _extract_cached_wav(self._src_path)
                if wav_p is not None and self._init_mci_locked(wav_p):
                    return True

        ffplay = shutil.which("ffplay")
        if ffplay:
            self._play_path = cand
            self._backend = "ffplay"
            if self._duration <= 0:
                self._duration = _probe_wav_or_media_duration(cand, fallback=1.0)
            return True
        return False

    def _init_mci_locked(self, path: Path) -> bool:
        try:
            import ctypes

            alias = f"mtools_{uuid.uuid4().hex[:10]}"
            buf = ctypes.create_unicode_buffer(256)
            winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
            rc = winmm.mciSendStringW(f'open "{path}" type mpegvideo alias {alias}', buf, 255, 0)
            if rc != 0:
                rc = winmm.mciSendStringW(f'open "{path}" alias {alias}', buf, 255, 0)
            if rc != 0:
                return False
            winmm.mciSendStringW(f"set {alias} time format milliseconds", buf, 255, 0)
            if winmm.mciSendStringW(f"status {alias} length", buf, 255, 0) == 0 and buf.value.strip().isdigit():
                ms = int(buf.value.strip())
                if ms > 0:
                    self._duration = ms / 1000.0
            self._mci_alias = alias
            self._play_path = path
            self._backend = "mci"
            return True
        except Exception:
            return False

    @property
    def duration(self) -> float:
        with self._lock:
            return max(0.0, self._duration)

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._playing and not self._paused

    def play(self) -> bool:
        with self._lock:
            if not self._ensure_loaded_locked():
                return False
            if self._duration > 0 and self._pos_sec >= self._duration - 0.03:
                self._pos_sec = 0.0
                if self._backend == "nssound" and self._ns_sound is not None:
                    self._ns_sound.stop()
                    self._ns_sound.setCurrentTime_(0.0)
                    self._paused = False

            if self._backend == "nssound" and self._ns_sound is not None:
                if self._paused and bool(self._ns_sound.isPlaying()):
                    self._ns_sound.resume()
                else:
                    if bool(self._ns_sound.isPlaying()):
                        self._ns_sound.stop()
                    self._ns_sound.setCurrentTime_(max(0.0, self._pos_sec))
                    self._ns_sound.play()
                self._playing = True
                self._paused = False
                return True

            if self._backend == "mci" and self._mci_alias:
                import ctypes

                buf = ctypes.create_unicode_buffer(256)
                ms = max(0, int(round(self._pos_sec * 1000.0)))
                ctypes.windll.winmm.mciSendStringW(f"play {self._mci_alias} from {ms}", buf, 255, 0)  # type: ignore[attr-defined]
                self._playing = True
                self._paused = False
                return True

            if self._backend == "ffplay" and self._play_path is not None:
                self._kill_proc_locked()
                ffplay = shutil.which("ffplay")
                if not ffplay:
                    return False
                self._proc = subprocess.Popen(
                    [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-ss", f"{self._pos_sec:.3f}", str(self._play_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self._play_started_pos = self._pos_sec
                self._play_started_wall = time.monotonic()
                self._playing = True
                self._paused = False
                return True
            return False

    def pause(self) -> None:
        with self._lock:
            if not self._playing or self._paused:
                return
            if self._backend == "nssound" and self._ns_sound is not None:
                try:
                    self._pos_sec = float(self._ns_sound.currentTime() or self._pos_sec)
                    self._ns_sound.pause()
                except Exception:
                    pass
                self._paused = True
            elif self._backend == "mci" and self._mci_alias:
                try:
                    import ctypes

                    buf = ctypes.create_unicode_buffer(256)
                    winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
                    if winmm.mciSendStringW(f"status {self._mci_alias} position", buf, 255, 0) == 0 and buf.value.strip().isdigit():
                        self._pos_sec = int(buf.value.strip()) / 1000.0
                    winmm.mciSendStringW(f"pause {self._mci_alias}", buf, 255, 0)
                except Exception:
                    pass
                self._paused = True
            elif self._backend == "ffplay":
                self._pos_sec = min(
                    self._duration or 1e9,
                    self._play_started_pos + max(0.0, time.monotonic() - self._play_started_wall),
                )
                self._kill_proc_locked()
                self._paused = True

    def seek(self, target_sec: float) -> None:
        with self._lock:
            self._ensure_loaded_locked()
            clamped = max(0.0, min(target_sec, self._duration if self._duration > 0 else target_sec))
            self._pos_sec = clamped
            was_active = self._playing and not self._paused

            if self._backend == "nssound" and self._ns_sound is not None:
                try:
                    self._ns_sound.setCurrentTime_(clamped)
                    if was_active and not bool(self._ns_sound.isPlaying()):
                        self._ns_sound.play()
                except Exception:
                    pass
            elif self._backend == "mci" and self._mci_alias:
                try:
                    import ctypes

                    buf = ctypes.create_unicode_buffer(256)
                    ms = max(0, int(round(clamped * 1000.0)))
                    winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
                    if was_active:
                        winmm.mciSendStringW(f"play {self._mci_alias} from {ms}", buf, 255, 0)
                    else:
                        winmm.mciSendStringW(f"seek {self._mci_alias} to {ms}", buf, 255, 0)
                except Exception:
                    pass
            elif self._backend == "ffplay" and was_active and self._play_path is not None:
                self._kill_proc_locked()
                ffplay = shutil.which("ffplay")
                if ffplay:
                    self._proc = subprocess.Popen(
                        [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-ss", f"{clamped:.3f}", str(self._play_path)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    self._play_started_pos = clamped
                    self._play_started_wall = time.monotonic()

    def poll_position(self) -> tuple[float, bool]:
        """返回 (当前秒数, 是否仍在播放中)；自然播完时自动归位状态。"""
        with self._lock:
            if not self._playing:
                return self._pos_sec, False
            if self._paused:
                return self._pos_sec, False

            if self._backend == "nssound" and self._ns_sound is not None:
                still_playing = bool(self._ns_sound.isPlaying())
                cur = float(self._ns_sound.currentTime() or 0.0)
                if not still_playing:
                    self._playing = False
                    self._paused = False
                    self._pos_sec = 0.0
                    return (self._duration if self._duration > 0 else cur), False
                self._pos_sec = cur
                return cur, True

            if self._backend == "mci" and self._mci_alias:
                try:
                    import ctypes

                    buf = ctypes.create_unicode_buffer(256)
                    winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
                    if winmm.mciSendStringW(f"status {self._mci_alias} position", buf, 255, 0) == 0 and buf.value.strip().isdigit():
                        self._pos_sec = int(buf.value.strip()) / 1000.0
                    mode_buf = ctypes.create_unicode_buffer(64)
                    winmm.mciSendStringW(f"status {self._mci_alias} mode", mode_buf, 63, 0)
                    mode = mode_buf.value.strip().lower()
                    if mode not in ("playing", "seeking"):
                        self._playing = False
                        self._paused = False
                        end_pos = self._duration if self._duration > 0 else self._pos_sec
                        self._pos_sec = 0.0
                        return end_pos, False
                    return self._pos_sec, True
                except Exception:
                    self._playing = False
                    return self._pos_sec, False

            if self._backend == "ffplay":
                cur = self._play_started_pos + max(0.0, time.monotonic() - self._play_started_wall)
                proc_done = self._proc is None or (self._proc.poll() is not None)
                if proc_done or (self._duration > 0 and cur >= self._duration):
                    self._kill_proc_locked()
                    self._playing = False
                    self._paused = False
                    self._pos_sec = 0.0
                    return (self._duration if self._duration > 0 else cur), False
                self._pos_sec = cur
                return cur, True

            return self._pos_sec, False

    def _kill_proc_locked(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=0.3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def close(self) -> None:
        with self._lock:
            self._playing = False
            self._paused = False
            self._pos_sec = 0.0
            if self._backend == "nssound" and self._ns_sound is not None:
                try:
                    self._ns_sound.stop()
                except Exception:
                    pass
                self._ns_sound = None
            elif self._backend == "mci" and self._mci_alias:
                try:
                    import ctypes

                    buf = ctypes.create_unicode_buffer(64)
                    ctypes.windll.winmm.mciSendStringW(f"close {self._mci_alias}", buf, 63, 0)  # type: ignore[attr-defined]
                except Exception:
                    pass
                self._mci_alias = ""
            self._kill_proc_locked()
            self._backend = "none"
            self._init_attempted = False


def _safe_ctrl_update(*controls: ft.Control) -> None:
    for c in controls:
        try:
            if getattr(c, "page", None) is not None:
                c.update()
        except Exception:
            pass


def build_inline_audio_player(
    page: Any,
    audio_path: str | Path,
    *,
    duration_s: float = 0.0,
) -> ft.Control:
    """构建原生风格内联音频进度条播放器（▶/⏸ + 可实时拖拽进度条 + 时间码）。"""
    p = Path(str(audio_path))
    est_dur = max(0.1, float(duration_s or 0.0) or _probe_wav_or_media_duration(p, fallback=1.0) or 1.0)
    ctrl = NativeAudioController(p, fallback_duration=est_dur)
    slot_id = f"aud_{uuid.uuid4().hex[:10]}"

    state: dict[str, Any] = {
        "closed": False,
        "dragging": False,
        "loop_running": False,
        "dur": est_dur,
    }

    play_btn = ft.IconButton(
        icon=ft.Icons.PLAY_ARROW_ROUNDED,
        icon_size=20,
        width=34,
        height=34,
        padding=0,
        tooltip="播放 / 暂停",
        style=ft.ButtonStyle(
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            color=ft.Colors.ON_PRIMARY_CONTAINER,
            shape=ft.CircleBorder(),
        ),
    )
    slider = ft.Slider(
        min=0.0,
        max=est_dur,
        value=0.0,
        expand=True,
    )
    time_lbl = ft.Text(
        f"00:00.0 / {_fmt_media_time(est_dur)}",
        size=11.5,
        color=ft.Colors.ON_SURFACE_VARIANT,
    )

    def _sync_duration_from_ctrl() -> None:
        real_d = ctrl.duration
        if real_d > 0.05 and abs(real_d - state["dur"]) > 0.02:
            state["dur"] = real_d
            slider.max = real_d

    async def _tick_loop() -> None:
        state["loop_running"] = True
        try:
            while not state["closed"]:
                pos, active = ctrl.poll_position()
                _sync_duration_from_ctrl()
                dur_now = state["dur"]
                if not active:
                    if not state["dragging"]:
                        slider.value = 0.0
                        time_lbl.value = f"00:00.0 / {_fmt_media_time(dur_now)}"
                    play_btn.icon = ft.Icons.PLAY_ARROW_ROUNDED
                    _safe_ctrl_update(play_btn, slider, time_lbl)
                    break
                if not state["dragging"]:
                    clamped = max(0.0, min(pos, dur_now))
                    slider.value = clamped
                    time_lbl.value = f"{_fmt_media_time(clamped)} / {_fmt_media_time(dur_now)}"
                    _safe_ctrl_update(slider, time_lbl)
                await asyncio.sleep(0.05)
        finally:
            state["loop_running"] = False

    def _start_tick_if_needed() -> None:
        if state["loop_running"] or page is None or not hasattr(page, "run_task"):
            return
        if not asyncio.iscoroutinefunction(_tick_loop):
            return
        try:
            page.run_task(_tick_loop)
        except Exception:
            pass

    def _pause_external() -> None:
        ctrl.pause()
        play_btn.icon = ft.Icons.PLAY_ARROW_ROUNDED
        _safe_ctrl_update(play_btn)

    def _release_all() -> None:
        state["closed"] = True
        ctrl.close()

    MEDIA_PLAYER_HUB.register(slot_id, _pause_external, _release_all)

    def _on_toggle(_e: Any = None) -> None:
        if ctrl.is_playing:
            ctrl.pause()
            play_btn.icon = ft.Icons.PLAY_ARROW_ROUNDED
            _safe_ctrl_update(play_btn)
        else:
            MEDIA_PLAYER_HUB.activate(slot_id)
            if ctrl.play():
                _sync_duration_from_ctrl()
                play_btn.icon = ft.Icons.PAUSE_ROUNDED
                _safe_ctrl_update(play_btn, slider, time_lbl)
                _start_tick_if_needed()

    def _on_drag_start(_e: Any = None) -> None:
        state["dragging"] = True

    def _on_drag_change(e: Any) -> None:
        raw_v = float(e.control.value or 0.0)
        clamped = max(0.0, min(raw_v, state["dur"]))
        time_lbl.value = f"{_fmt_media_time(clamped)} / {_fmt_media_time(state['dur'])}"
        if not state["dragging"]:
            ctrl.seek(clamped)
        _safe_ctrl_update(time_lbl)

    def _on_drag_end(e: Any) -> None:
        raw_v = float(e.control.value or 0.0)
        clamped = max(0.0, min(raw_v, state["dur"]))
        state["dragging"] = False
        ctrl.seek(clamped)
        time_lbl.value = f"{_fmt_media_time(clamped)} / {_fmt_media_time(state['dur'])}"
        _safe_ctrl_update(slider, time_lbl)

    play_btn.on_click = _on_toggle
    slider.on_change_start = _on_drag_start
    slider.on_change = _on_drag_change
    slider.on_change_end = _on_drag_end

    return ft.Container(
        bgcolor=ft.Colors.with_opacity(0.45, ft.Colors.SURFACE_CONTAINER_HIGHEST),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.4, ft.Colors.OUTLINE_VARIANT)),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=10, vertical=4),
        content=ft.Row(
            controls=[play_btn, slider, time_lbl],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


def build_inline_video_player(
    page: Any,
    video_path: str | Path,
    *,
    preview_img_src: str = "",
    height: int = 215,
    on_open_fullscreen: Optional[Callable[[], None]] = None,
) -> ft.Control:
    """构建带原生进度条、实时拖动预览与音画同步的内联视频播放器组件。"""
    vp = Path(str(video_path))
    if vp.suffix.lower() in {".gif", ".webp", ".png", ".jpg", ".jpeg"}:
        img_ctrl = ft.Image(src=str(vp), height=height, fit=ft.BoxFit.CONTAIN, border_radius=8)
        return ft.Container(
            content=img_ctrl,
            alignment=ft.Alignment.CENTER,
            on_click=(lambda _: on_open_fullscreen()) if on_open_fullscreen else None,
        )

    fps = 24.0
    total_frames = 1
    first_src = preview_img_src
    try:
        import cv2

        cap_probe = cv2.VideoCapture(str(vp))
        try:
            if cap_probe.isOpened():
                raw_fps = float(cap_probe.get(cv2.CAP_PROP_FPS) or 0.0)
                if 1.0 <= raw_fps <= 240.0:
                    fps = raw_fps
                total_frames = max(1, int(cap_probe.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
                if not first_src:
                    ok_f, bgr = cap_probe.read()
                    if ok_f and bgr is not None:
                        ok_e, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                        if ok_e:
                            first_src = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")
        finally:
            cap_probe.release()
    except Exception:
        pass

    duration_s = total_frames / fps if total_frames > 1 else 0.0
    aud_ctrl = NativeAudioController(vp, fallback_duration=duration_s)
    slot_id = f"vid_{uuid.uuid4().hex[:10]}"
    cap_lock = threading.Lock()
    scrub_lock = threading.Lock()

    state: dict[str, Any] = {
        "closed": False,
        "playing": False,
        "dragging": False,
        "frame_idx": 0,
        "pending_seek_frame": None,
        "loop_running": False,
        "cap": None,
        "scrub_target": None,
        "scrub_busy": False,
    }

    frame_img = ft.Image(
        src=first_src or str(vp),
        height=height,
        fit=ft.BoxFit.CONTAIN,
        gapless_playback=True,
        border_radius=8,
    )
    play_btn = ft.IconButton(
        icon=ft.Icons.PLAY_ARROW_ROUNDED,
        icon_size=20,
        width=34,
        height=34,
        padding=0,
        tooltip="播放 / 暂停",
        style=ft.ButtonStyle(
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            color=ft.Colors.ON_PRIMARY_CONTAINER,
            shape=ft.CircleBorder(),
        ),
    )
    slider = ft.Slider(
        min=0.0,
        max=float(max(1, total_frames - 1)),
        value=0.0,
        expand=True,
        disabled=(total_frames <= 1),
    )
    time_lbl = ft.Text(
        f"00:00.0 / {_fmt_media_time(duration_s)}",
        size=11.5,
        color=ft.Colors.ON_SURFACE_VARIANT,
    )

    def _encode_bgr(bgr: Any, quality: int = 85) -> str:
        import cv2

        h, w = bgr.shape[:2]
        if max(h, w) > 960:
            scale = 960.0 / float(max(h, w))
            bgr = cv2.resize(bgr, (max(2, int(w * scale)), max(2, int(h * scale))), interpolation=cv2.INTER_AREA)
        ok_e, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok_e:
            return ""
        return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")

    def _ensure_cap_locked() -> Any:
        if state["closed"]:
            return None
        if state["cap"] is None:
            import cv2

            c = cv2.VideoCapture(str(vp))
            if not c.isOpened():
                c.release()
                return None
            state["cap"] = c
        return state["cap"]

    def _decode_frame_sync(seek_idx: Optional[int], step: int) -> tuple[str, int, bool]:
        import cv2

        with cap_lock:
            cap = _ensure_cap_locked()
            if cap is None:
                return "", 0, True
            if seek_idx is not None:
                cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, seek_idx))
                state["frame_idx"] = max(0, seek_idx)
            elif step > 1:
                for _ in range(step - 1):
                    cap.grab()
            ok_f, bgr = cap.read()
            if not ok_f or bgr is None:
                state["frame_idx"] = max(0, total_frames - 1)
                return "", state["frame_idx"], True
            cur_pos = max(0, int(cap.get(cv2.CAP_PROP_POS_FRAMES) or (state["frame_idx"] + 1)) - 1)
            state["frame_idx"] = cur_pos
        return _encode_bgr(bgr), cur_pos, False

    def _scrub_worker() -> None:
        while True:
            with scrub_lock:
                target = state["scrub_target"]
                state["scrub_target"] = None
                if target is None or state["closed"]:
                    state["scrub_busy"] = False
                    return
            enc, cur_pos, _ = _decode_frame_sync(int(target), 1)
            if enc and not state["closed"]:
                frame_img.src = enc
                _safe_ctrl_update(frame_img)

    def _schedule_live_scrub(frame_idx: int) -> None:
        with scrub_lock:
            state["scrub_target"] = frame_idx
            if not state["scrub_busy"]:
                state["scrub_busy"] = True
                threading.Thread(target=_scrub_worker, daemon=True, name="inline-vid-scrub").start()

    async def _video_loop() -> None:
        state["loop_running"] = True
        target_fps = min(fps, 25.0)
        frame_step = max(1, int(round(fps / target_fps)))
        interval = frame_step / fps
        try:
            while not state["closed"] and state["playing"]:
                if state["dragging"]:
                    await asyncio.sleep(0.04)
                    continue
                t0 = time.perf_counter()
                seek_f = state["pending_seek_frame"]
                state["pending_seek_frame"] = None
                enc, cur_pos, ended = await asyncio.to_thread(_decode_frame_sync, seek_f, frame_step)
                if state["closed"]:
                    break
                if ended:
                    state["playing"] = False
                    state["frame_idx"] = max(0, total_frames - 1)
                    aud_ctrl.pause()
                    aud_ctrl.seek(0.0)
                    play_btn.icon = ft.Icons.PLAY_ARROW_ROUNDED
                    slider.value = float(max(1, total_frames - 1))
                    time_lbl.value = f"{_fmt_media_time(duration_s)} / {_fmt_media_time(duration_s)}"
                    _safe_ctrl_update(play_btn, slider, time_lbl)
                    break
                if enc:
                    frame_img.src = enc
                    if not state["dragging"]:
                        slider.value = float(min(cur_pos, max(1, total_frames - 1)))
                        time_lbl.value = f"{_fmt_media_time(cur_pos / fps)} / {_fmt_media_time(duration_s)}"
                    _safe_ctrl_update(frame_img, slider, time_lbl)
                dt = time.perf_counter() - t0
                await asyncio.sleep(max(0.008, interval - dt))
        finally:
            state["loop_running"] = False

    def _pause_inline() -> None:
        state["playing"] = False
        aud_ctrl.pause()
        play_btn.icon = ft.Icons.PLAY_ARROW_ROUNDED
        _safe_ctrl_update(play_btn)

    def _release_inline() -> None:
        state["closed"] = True
        state["playing"] = False
        aud_ctrl.close()
        with cap_lock:
            if state["cap"] is not None:
                try:
                    state["cap"].release()
                except Exception:
                    pass
                state["cap"] = None

    MEDIA_PLAYER_HUB.register(slot_id, _pause_inline, _release_inline)

    def _toggle_play(_e: Any = None) -> None:
        if state["playing"]:
            _pause_inline()
        else:
            MEDIA_PLAYER_HUB.activate(slot_id)
            if state["frame_idx"] >= total_frames - 1:
                state["frame_idx"] = 0
                state["pending_seek_frame"] = 0
                aud_ctrl.seek(0.0)
            state["playing"] = True
            aud_ctrl.play()
            play_btn.icon = ft.Icons.PAUSE_ROUNDED
            _safe_ctrl_update(play_btn)
            if not state["loop_running"] and page is not None and hasattr(page, "run_task"):
                try:
                    page.run_task(_video_loop)
                except Exception:
                    pass

    def _on_drag_start(_e: Any = None) -> None:
        state["dragging"] = True

    def _on_drag_change(e: Any) -> None:
        idx = max(0, min(int(round(float(e.control.value or 0.0))), max(0, total_frames - 1)))
        sec = idx / fps
        time_lbl.value = f"{_fmt_media_time(sec)} / {_fmt_media_time(duration_s)}"
        _safe_ctrl_update(time_lbl)
        _schedule_live_scrub(idx)
        if not state["dragging"]:
            state["pending_seek_frame"] = idx
            aud_ctrl.seek(sec)

    def _on_drag_end(e: Any) -> None:
        idx = max(0, min(int(round(float(e.control.value or 0.0))), max(0, total_frames - 1)))
        sec = idx / fps
        state["dragging"] = False
        state["pending_seek_frame"] = idx
        aud_ctrl.seek(sec)
        time_lbl.value = f"{_fmt_media_time(sec)} / {_fmt_media_time(duration_s)}"
        _safe_ctrl_update(slider, time_lbl)
        _schedule_live_scrub(idx)

    def _open_full(_e: Any = None) -> None:
        _pause_inline()
        if on_open_fullscreen is not None:
            on_open_fullscreen()

    play_btn.on_click = _toggle_play
    slider.on_change_start = _on_drag_start
    slider.on_change = _on_drag_change
    slider.on_change_end = _on_drag_end

    bar_controls: list[ft.Control] = [play_btn, slider, time_lbl]
    if on_open_fullscreen is not None:
        bar_controls.append(
            ft.IconButton(
                icon=ft.Icons.FULLSCREEN_ROUNDED,
                icon_size=19,
                width=30,
                height=30,
                padding=0,
                tooltip="大屏逐帧预览",
                on_click=_open_full,
            )
        )

    stage = ft.Container(
        content=frame_img,
        bgcolor="#0B0E14",
        border_radius=8,
        padding=4,
        alignment=ft.Alignment.CENTER,
        on_click=_toggle_play,
        tooltip="点击播放 / 暂停",
    )
    transport = ft.Container(
        bgcolor=ft.Colors.with_opacity(0.45, ft.Colors.SURFACE_CONTAINER_HIGHEST),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.4, ft.Colors.OUTLINE_VARIANT)),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=10, vertical=3),
        content=ft.Row(
            controls=bar_controls,
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
    return ft.Column(controls=[stage, transport], spacing=6, tight=True)
