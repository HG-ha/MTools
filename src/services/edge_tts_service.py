# -*- coding: utf-8 -*-
"""Edge TTS 在线神经网络语音合成服务模块。

基于 Microsoft Edge Read Aloud 在线语音接口（edge-tts），无需本地模型即可合成高质量多语言语音与字幕。
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional, TYPE_CHECKING

from utils import logger

if TYPE_CHECKING:
    from services import FFmpegService


POPULAR_EDGE_VOICES: list[dict[str, str]] = [
    {"ShortName": "zh-CN-XiaoxiaoNeural", "Locale": "zh-CN", "Gender": "Female", "FriendlyName": "晓晓 (普通话·女·温暖自然)"},
    {"ShortName": "zh-CN-YunxiNeural", "Locale": "zh-CN", "Gender": "Male", "FriendlyName": "云希 (普通话·男·阳光清晰)"},
    {"ShortName": "zh-CN-YunyangNeural", "Locale": "zh-CN", "Gender": "Male", "FriendlyName": "云扬 (普通话·男·新闻播音)"},
    {"ShortName": "zh-CN-XiaoyiNeural", "Locale": "zh-CN", "Gender": "Female", "FriendlyName": "晓伊 (普通话·女·活泼甜美)"},
    {"ShortName": "zh-CN-YunjianNeural", "Locale": "zh-CN", "Gender": "Male", "FriendlyName": "云健 (普通话·男·沉稳解说)"},
    {"ShortName": "zh-CN-YunxiaNeural", "Locale": "zh-CN", "Gender": "Male", "FriendlyName": "云夏 (普通话·男·少年)"},
    {"ShortName": "zh-CN-liaoning-XiaobeiNeural", "Locale": "zh-CN", "Gender": "Female", "FriendlyName": "晓北 (东北话·女)"},
    {"ShortName": "zh-CN-shaanxi-XiaoniNeural", "Locale": "zh-CN", "Gender": "Female", "FriendlyName": "晓妮 (陕西话·女)"},
    {"ShortName": "zh-HK-HiuMaanNeural", "Locale": "zh-HK", "Gender": "Female", "FriendlyName": "曉曼 (粤语·女)"},
    {"ShortName": "zh-HK-WanLungNeural", "Locale": "zh-HK", "Gender": "Male", "FriendlyName": "雲龍 (粤语·男)"},
    {"ShortName": "zh-TW-HsiaoChenNeural", "Locale": "zh-TW", "Gender": "Female", "FriendlyName": "曉臻 (台湾国语·女)"},
    {"ShortName": "zh-TW-YunJheNeural", "Locale": "zh-TW", "Gender": "Male", "FriendlyName": "雲哲 (台湾国语·男)"},
    {"ShortName": "en-US-AriaNeural", "Locale": "en-US", "Gender": "Female", "FriendlyName": "Aria (美式英语·女)"},
    {"ShortName": "en-US-JennyNeural", "Locale": "en-US", "Gender": "Female", "FriendlyName": "Jenny (美式英语·女)"},
    {"ShortName": "en-US-GuyNeural", "Locale": "en-US", "Gender": "Male", "FriendlyName": "Guy (美式英语·男)"},
    {"ShortName": "en-US-AndrewNeural", "Locale": "en-US", "Gender": "Male", "FriendlyName": "Andrew (美式英语·男·多语言)"},
    {"ShortName": "en-US-AvaNeural", "Locale": "en-US", "Gender": "Female", "FriendlyName": "Ava (美式英语·女·多语言)"},
    {"ShortName": "en-GB-SoniaNeural", "Locale": "en-GB", "Gender": "Female", "FriendlyName": "Sonia (英式英语·女)"},
    {"ShortName": "en-GB-RyanNeural", "Locale": "en-GB", "Gender": "Male", "FriendlyName": "Ryan (英式英语·男)"},
    {"ShortName": "ja-JP-NanamiNeural", "Locale": "ja-JP", "Gender": "Female", "FriendlyName": "Nanami 七海 (日语·女)"},
    {"ShortName": "ja-JP-KeitaNeural", "Locale": "ja-JP", "Gender": "Male", "FriendlyName": "Keita 圭太 (日语·男)"},
    {"ShortName": "ko-KR-SunHiNeural", "Locale": "ko-KR", "Gender": "Female", "FriendlyName": "Sun-Hi (韩语·女)"},
    {"ShortName": "ko-KR-InJoonNeural", "Locale": "ko-KR", "Gender": "Male", "FriendlyName": "InJoon (韩语·男)"},
    {"ShortName": "fr-FR-DeniseNeural", "Locale": "fr-FR", "Gender": "Female", "FriendlyName": "Denise (法语·女)"},
    {"ShortName": "de-DE-KatjaNeural", "Locale": "de-DE", "Gender": "Female", "FriendlyName": "Katja (德语·女)"},
    {"ShortName": "es-ES-ElviraNeural", "Locale": "es-ES", "Gender": "Female", "FriendlyName": "Elvira (西班牙语·女)"},
]


def speed_to_edge_rate(speed: float) -> str:
    """将倍率语速 (0.5x - 2.0x) 转换为 Edge TTS 百分比字符串（如 +20% / -20%）。"""
    pct = round((float(speed) - 1.0) * 100)
    pct = max(-50, min(100, pct))
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


def format_signed_unit(value: int | float, unit: str) -> str:
    """格式化带正负号的 Edge TTS 参数（如 +0Hz、-10%）。"""
    iv = int(round(value))
    return f"+{iv}{unit}" if iv >= 0 else f"{iv}{unit}"


def format_edge_voice_label(voice: dict[str, Any]) -> str:
    """格式化音色下拉显示文本。"""
    short = str(voice.get("ShortName", ""))
    friendly = str(voice.get("FriendlyName") or "")
    if friendly and not friendly.startswith("Microsoft "):
        return f"{short}  ·  {friendly}"
    locale = str(voice.get("Locale", ""))
    gender = "女" if voice.get("Gender") == "Female" else "男" if voice.get("Gender") == "Male" else ""
    suffix = "·".join(p for p in (locale, gender) if p)
    return f"{short}  ({suffix})" if suffix else short


class EdgeTTSService:
    """Microsoft Edge 在线语音合成服务。"""

    def __init__(self) -> None:
        self._voices_cache: Optional[list[dict[str, Any]]] = None

    @staticmethod
    def _filter_voices(voices: list[dict[str, Any]], locale_prefix: str = "") -> list[dict[str, Any]]:
        prefix = (locale_prefix or "").strip().lower()
        if not prefix:
            return list(voices)
        return [
            v for v in voices
            if str(v.get("Locale", "")).lower().startswith(prefix)
            or str(v.get("ShortName", "")).lower().startswith(prefix)
        ]

    def get_popular_voices(self, locale_prefix: str = "") -> list[dict[str, Any]]:
        """获取内置精选 Edge 音色列表（离线即时可用）。"""
        return self._filter_voices(POPULAR_EDGE_VOICES, locale_prefix)

    async def list_voices(
        self,
        locale_prefix: str = "",
        force_refresh: bool = False,
        proxy: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """获取 Edge TTS 可用音色列表；失败时自动回退到精选列表。"""
        if self._voices_cache is None or force_refresh:
            try:
                import edge_tts

                voices = await edge_tts.list_voices(proxy=proxy)
                if voices:
                    self._voices_cache = sorted(
                        voices,
                        key=lambda v: (
                            0 if str(v.get("Locale", "")).startswith("zh") else 1,
                            str(v.get("Locale", "")),
                            str(v.get("ShortName", "")),
                        ),
                    )
            except Exception as exc:
                logger.warning(f"获取在线 Edge 音色列表失败，使用内置音色表: {exc}")

        source = self._voices_cache if self._voices_cache else POPULAR_EDGE_VOICES
        return self._filter_voices(source, locale_prefix)

    async def synthesize_to_file(
        self,
        text: str,
        output_path: Path,
        *,
        voice: str = "zh-CN-XiaoxiaoNeural",
        rate: str = "+0%",
        volume: str = "+0%",
        pitch: str = "+0Hz",
        output_format: str = "mp3",
        ffmpeg_service: Optional['FFmpegService'] = None,
        subtitle_path: Optional[Path] = None,
        proxy: Optional[str] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None,
    ) -> Path:
        """调用 Edge TTS 合成语音并保存到指定文件。"""
        content = (text or "").strip()
        if not content:
            raise ValueError("输入文本不能为空")

        try:
            import edge_tts
        except ImportError as exc:
            raise RuntimeError("edge-tts 未安装，请运行: uv sync") from exc

        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fmt = (output_format or "mp3").lower().lstrip(".")

        if progress_callback:
            progress_callback(0.1, f"正在连接 Edge TTS ({voice})...")

        comm = edge_tts.Communicate(
            content,
            voice=voice or "zh-CN-XiaoxiaoNeural",
            rate=rate or "+0%",
            volume=volume or "+0%",
            pitch=pitch or "+0Hz",
            proxy=proxy,
        )
        submaker = edge_tts.SubMaker() if subtitle_path is not None else None

        tmp_mp3: Optional[Path] = None
        if fmt == "wav":
            fd, tmp_name = tempfile.mkstemp(suffix=".mp3", dir=str(output_path.parent))
            os_close_fd(fd)
            tmp_mp3 = Path(tmp_name)
            audio_target = tmp_mp3
        else:
            audio_target = output_path

        audio_bytes = 0
        try:
            with open(audio_target, "wb") as f:
                async for chunk in comm.stream():
                    ctype = chunk.get("type")
                    if ctype == "audio":
                        data = chunk.get("data", b"")
                        if data:
                            f.write(data)
                            audio_bytes += len(data)
                    elif ctype in ("WordBoundary", "SentenceBoundary") and submaker is not None:
                        try:
                            submaker.feed(chunk)
                        except Exception as sub_exc:
                            logger.debug(f"Edge TTS 字幕事件写入忽略: {sub_exc}")

            if audio_bytes == 0:
                raise RuntimeError("Edge TTS 未返回任何音频数据，请检查网络或文本内容")

            if subtitle_path is not None and submaker is not None:
                srt_text = submaker.get_srt()
                if srt_text.strip():
                    sub_out = Path(subtitle_path)
                    sub_out.parent.mkdir(parents=True, exist_ok=True)
                    sub_out.write_text(srt_text, encoding="utf-8")

            if fmt == "wav":
                if progress_callback:
                    progress_callback(0.85, "正在转换为 WAV 格式...")
                self._convert_mp3_to_wav(audio_target, output_path, ffmpeg_service)

            if progress_callback:
                progress_callback(1.0, "合成完成")
            return output_path
        finally:
            if tmp_mp3 is not None:
                tmp_mp3.unlink(missing_ok=True)

    @staticmethod
    def _convert_mp3_to_wav(
        mp3_path: Path,
        wav_path: Path,
        ffmpeg_service: Optional['FFmpegService'] = None,
    ) -> None:
        ffmpeg_cmd = "ffmpeg"
        if ffmpeg_service is not None:
            resolved = ffmpeg_service.get_ffmpeg_path()
            if resolved:
                ffmpeg_cmd = str(resolved)
        cmd = [
            ffmpeg_cmd,
            "-y",
            "-i",
            str(mp3_path),
            str(wav_path),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120.0,
            creationflags=creationflags,
        )
        if result.returncode != 0:
            raise RuntimeError(f"FFmpeg 转换 WAV 失败: {result.stderr[:240]}")


def os_close_fd(fd: int) -> None:
    import os
    os.close(fd)
