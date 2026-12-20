# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from mcp_server import ffmpeg_ops
from mcp_server.helpers import convert_subtitle_file, fail, ok, quality_value, resolve_input, resolve_output
from mcp_server.media_ops import (
    generate_subtitle_srt,
    load_asr_model,
    merge_ts_files,
    subtitle_remove_video,
    video_enhance,
    video_interpolate,
    vocal_separate_audio,
    vocal_separate_video,
)
from mcp_server.handlers import register_handler
from mcp_server.runtime import get_config_service, get_ffmpeg_service, get_output_dir


def register_handlers_only() -> None:
    register_handler("mtools_audio", _mtools_audio_impl())
    register_handler("mtools_video", _mtools_video_impl())
    register_handler("mtools_subtitle_convert", _mtools_subtitle_convert_impl())


def register_subtitle_only(mcp) -> None:
    """仅注册字幕转换 MCP 工具（handler 需已由 register_handlers_only 注册）。"""
    fn = _mtools_subtitle_convert_impl()
    register_handler("mtools_subtitle_convert", fn)
    mcp.tool()(fn)


def register(mcp) -> None:
    register_handlers_only()
    mcp.tool()(_mtools_audio_impl())
    mcp.tool()(_mtools_video_impl())
    mcp.tool()(_mtools_subtitle_convert_impl())


def _mtools_audio_impl():
    def mtools_audio(
        action: Literal["format", "compress", "speed", "vocal_extraction", "to_text", "live_transcribe", "text_to_speech", "edit", "effects", "split_track"],
        input_path: str = "",
        output_path: str = "",
        input_paths: str = "",
        text: str = "",
        speed: float = 1.0,
        quality: Literal["high", "medium", "low"] = "medium",
        target_format: str = "mp3",
        bitrate: int = 128,
        sample_rate: str = "original",
        channels: str = "original",
        language: str = "zh",
        model_key: str = "",
        vocal_output: Literal["vocals", "instrumental", "both"] = "both",
        tts_engine: Literal["local", "edge"] = "local",
        voice: str = "zh-CN-XiaoxiaoNeural",
        pitch: str = "+0Hz",
        volume: str = "+0%",
        audio_edit_mode: Literal["trim", "concat", "loudnorm", "gain"] = "trim",
        start_time: str = "0",
        end_time: str = "",
        fade_in: float = 0.0,
        fade_out: float = 0.0,
        target_lufs: float = -16.0,
        gain_db: float = 0.0,
        audio_fx_op: Literal["effects", "waveform"] = "effects",
        denoise: bool = True,
        channel_mode: Literal["keep", "mono", "left", "right", "swap"] = "keep",
        bass_db: float = 0.0,
        treble_db: float = 0.0,
        color: str = "#4FACFE",
        split_mode: Literal["fixed", "timestamps", "silence"] = "fixed",
        segment_seconds: int = 300,
        noise_db: float = -35.0,
        min_silence: float = 0.6,
    ) -> str:
        """音频处理：格式转换/压缩/倍速/人声分离/语音转文字/文字转语音。"""
        try:
            cfg = get_config_service()
            ff = get_ffmpeg_service()
            if action == "text_to_speech":
                if not text.strip():
                    return fail("需要 text")
                engine = "edge" if (tts_engine == "edge" or model_key == "edge") else "local"
                fmt = (target_format or ("mp3" if engine == "edge" else "wav")).lower().lstrip(".")
                if engine == "edge":
                    import asyncio
                    from services.edge_tts_service import EdgeTTSService, speed_to_edge_rate
                    out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"edge_tts.{fmt}"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    rate = speed_to_edge_rate(speed)
                    asyncio.run(
                        EdgeTTSService().synthesize_to_file(
                            text,
                            out,
                            voice=voice or "zh-CN-XiaoxiaoNeural",
                            rate=rate,
                            volume=volume or "+0%",
                            pitch=pitch or "+0Hz",
                            output_format=fmt,
                            ffmpeg_service=ff,
                        )
                    )
                    return ok({"output_path": str(out), "engine": "edge", "voice": voice})
                from constants import DEFAULT_TTS_MODEL_KEY, TTS_MODELS
                from services.tts_service import TTSService
                tts = TTSService(cfg.get_data_dir() / "models" / "tts", ff)
                key = model_key or cfg.get_config_value("tts_model_key", DEFAULT_TTS_MODEL_KEY)
                info = TTS_MODELS.get(key)
                if info is None:
                    return fail(f"未知 TTS 模型: {key}")
                tts.load_model(key, info)
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"tts.{fmt}"
                out.parent.mkdir(parents=True, exist_ok=True)
                tts.generate_to_file(text, out, speed=speed, output_format=fmt)
                tts.unload_model()
                return ok({"output_path": str(out), "engine": "local", "model_key": key})
            if action == "live_transcribe":
                from services.live_transcribe_service import list_audio_input_devices
                return ok({"devices": list_audio_input_devices(), "note": "实时麦克风听写请在 MTools 桌面端『实时会议纪要』视图中启动"})
            src = resolve_input(input_path)
            if action == "format":
                from services.audio_service import AudioService
                out = resolve_output(src, output_path or None, suffix=f".{target_format}")
                sr = None if sample_rate in ("", "original") else int(sample_rate)
                ch = None if channels in ("", "original") else int(channels)
                br = f"{bitrate}k" if bitrate else None
                success, message = AudioService(ff).convert_audio(
                    src, out, output_format=target_format, bitrate=br, sample_rate=sr, channels=ch,
                )
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "compress":
                out = resolve_output(src, output_path or None, suffix=".mp3")
                q = quality_value(quality)
                br = 192 if q >= 90 else 128 if q >= 80 else 96
                success, message = ffmpeg_ops.compress_audio(ff, src, out, br, sample_rate, channels)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "speed":
                out = resolve_output(src, output_path or None)
                success, message = ff.adjust_audio_speed(src, out, speed)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "vocal_extraction":
                out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "vocal_sep"
                vocals, inst = vocal_separate_audio(cfg, ff, src, out_dir, model_key or "kim_vocal_2")
                data = {"vocals": str(vocals), "instrumental": str(inst)}
                if vocal_output == "vocals":
                    return ok({"output_path": str(vocals)})
                if vocal_output == "instrumental":
                    return ok({"output_path": str(inst)})
                return ok(data)
            if action == "to_text":
                from services.speech_recognition_service import SpeechRecognitionService
                svc = SpeechRecognitionService(cfg.get_data_dir() / "models" / "whisper", ff)
                engine = load_asr_model(svc, cfg, model_key, language)
                result = svc.recognize(src, language=language)
                svc.unload_model()
                return ok({"text": result, "engine": engine})
            if action == "edit":
                from services.media_edit_service import MediaEditService
                edit_svc = MediaEditService(ff)
                if audio_edit_mode == "concat":
                    paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    if len(paths) < 2:
                        return fail("concat 模式需要 input_paths（至少 2 个路径）")
                    out = resolve_output(paths[0], output_path or None)
                    edit_svc.concat_audio(paths, out)
                    return ok({"output_path": str(out)})
                if audio_edit_mode == "trim":
                    out = resolve_output(src, output_path or None)
                    edit_svc.trim_audio(src, out, start_time=start_time, end_time=end_time, fade_in=fade_in, fade_out=fade_out)
                    return ok({"output_path": str(out)})
                if audio_edit_mode in ("loudnorm", "gain"):
                    out = resolve_output(src, output_path or None)
                    edit_svc.normalize_audio(src, out, mode=audio_edit_mode, target_lufs=target_lufs, gain_db=gain_db)
                    return ok({"output_path": str(out)})
                return fail(f"未知 audio_edit_mode: {audio_edit_mode}")
            if action == "effects":
                from services.media_pro_service import MediaProService
                mpro = MediaProService(ff)
                if audio_fx_op == "waveform":
                    out = resolve_output(src, output_path or None, suffix="_waveform.png")
                    return ok(mpro.render_waveform_png(src, out, color=color or "#4FACFE"))
                out = resolve_output(src, output_path or None)
                return ok(mpro.process_audio_effects(
                    src, out, denoise=denoise, channel_mode=channel_mode, bass_db=bass_db, treble_db=treble_db,
                ))
            if action == "split_track":
                from services.media_creative_service import MediaCreativeService
                mc = MediaCreativeService(ff)
                out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}_splits"
                if split_mode == "timestamps":
                    return ok(mc.split_audio_by_timestamps(src, out_dir, text))
                if split_mode == "silence":
                    return ok(mc.split_audio_by_silence(src, out_dir, noise_db=float(noise_db), min_silence=float(min_silence)))
                return ok(mc.split_audio_fixed(src, out_dir, segment_seconds=int(segment_seconds)))
            return fail(f"未知 action: {action}")
        except Exception as exc:
            return fail(str(exc))

    return mtools_audio


def _mtools_video_impl():
    def mtools_video(
        action: Literal[
            "compress", "convert", "extract_audio", "speed", "vocal_separation", "watermark",
            "repair", "enhance", "interpolation", "subtitle_remove", "subtitle", "screen_record",
            "ts_merge", "silence_remove", "trim_merge", "to_gif", "media_info",
            "subtitle_tool", "transform", "bgm_mix", "contact_sheet", "compose_fx",
        ],
        input_path: str = "",
        output_path: str = "",
        input_paths: str = "",
        speed: float = 1.0,
        quality: Literal["high", "medium", "low"] = "medium",
        target_format: str = "mp4",
        vcodec: str = "copy",
        acodec: str = "copy",
        watermark_text: str = "",
        watermark_position: str = "bottom_right",
        font_size: int = 24,
        watermark_opacity: int = 128,
        language: str = "zh",
        model_key: str = "",
        bitrate: int = 192,
        multiplier: float = 2.0,
        scene_detect: bool = True,
        subtitle_region: str = "bottom",
        vocal_keep: Literal["vocals", "instrumental"] = "vocals",
        max_enhance_frames: int = 0,
        enhance_scale: float = 0,
        crf: int = 0,
        scale: str = "original",
        fps: float = 0.0,
        preset: str = "medium",
        left: int = 0,
        top: int = 0,
        right: int = 0,
        bottom: int = 0,
        target_lang: str = "",
        bilingual: bool = False,
        burn_in: bool = False,
        silence_mode: Literal["ffmpeg", "vad"] = "ffmpeg",
        noise_db: float = -35.0,
        min_silence: float = 0.6,
        video_edit_mode: Literal["trim", "merge"] = "trim",
        start_time: str = "0",
        end_time: str = "",
        lossless: bool = True,
        gif_mode: Literal["gif", "webp", "frames", "thumbnail_grid"] = "gif",
        width: int = 480,
        duration: str = "",
        grid_cols: int = 4,
        grid_rows: int = 4,
        sub_op: Literal["shift", "bilingual", "clean"] = "shift",
        secondary_path: str = "",
        offset_seconds: float = 0.0,
        crop_box: str = "",
        auto_crop: bool = False,
        rotate_deg: int = 0,
        flip_h: bool = False,
        flip_v: bool = False,
        bgm_mode: Literal["mix", "replace"] = "mix",
        orig_volume: float = 1.0,
        bgm_volume: float = 0.35,
        loop_bgm: bool = True,
        height: int = 0,
        compose_mode: Literal["hstack", "vstack", "pip", "chromakey"] = "hstack",
        pip_position: Literal["top_left", "top_right", "bottom_left", "bottom_right"] = "bottom_right",
        key_color: str = "0x00FF00",
    ) -> str:
        """视频处理：压缩/转格式/提取音频/倍速/人声分离/水印/修复/增强/插帧/去字幕/生成字幕/TS合并。"""
        try:
            if action == "screen_record":
                return fail("录屏请使用 MTools 桌面版全局热键或录屏界面")
            cfg = get_config_service()
            ff = get_ffmpeg_service()

            if action == "ts_merge":
                paths = [resolve_input(p.strip()) for p in input_paths.split(",") if p.strip()]
                if not paths and input_path:
                    paths = [resolve_input(input_path)]
                if not paths:
                    return fail("ts_merge 需要 input_paths（逗号分隔）")
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "ts_merged.mp4"
                out.parent.mkdir(parents=True, exist_ok=True)
                success, message = merge_ts_files(ff, paths, out)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "trim_merge":
                from services.media_edit_service import MediaEditService
                edit_svc = MediaEditService(ff)
                if video_edit_mode == "merge":
                    paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    if len(paths) < 2:
                        return fail("merge 模式需要 input_paths（至少 2 个文件）")
                    out = resolve_output(paths[0], output_path or None)
                    edit_svc.merge_videos(paths, out, lossless=lossless)
                    return ok({"output_path": str(out)})
                src = resolve_input(input_path)
                out = resolve_output(src, output_path or None)
                if video_edit_mode == "cut_out":
                    edit_svc.cut_out_video_segment(src, out, start_time=start_time, end_time=end_time)
                else:
                    edit_svc.trim_video(src, out, start_time=start_time, end_time=end_time, lossless=lossless)
                return ok({"output_path": str(out)})

            src = resolve_input(input_path)
            if action == "compress":
                out = resolve_output(src, output_path or None, suffix=".mp4")
                q = quality_value(quality)
                use_crf = crf if crf > 0 else {90: 18, 80: 23, 65: 28}.get(q, 23)
                params = {
                    "mode": "simple",
                    "crf": use_crf,
                    "scale": scale or "original",
                    "fps_mode": "original" if fps <= 0 else "custom",
                    "fps": fps if fps > 0 else None,
                    "preset": preset or "medium",
                }
                success, message = ff.compress_video(src, out, params)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "convert":
                out = resolve_output(src, output_path or None, suffix=f".{target_format}")
                success, message = ffmpeg_ops.convert_video(ff, src, out, target_format, vcodec, acodec)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "extract_audio":
                out = resolve_output(src, output_path or None, suffix=f".{target_format}")
                success, message = ffmpeg_ops.extract_audio_from_video(ff, src, out, target_format, bitrate)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "speed":
                out = resolve_output(src, output_path or None, suffix=".mp4")
                success, message = ff.adjust_video_speed(src, out, speed)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "repair":
                out = resolve_output(src, output_path or None, suffix=".mp4")
                success, message = ff.repair_video(src, out)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "watermark":
                if not watermark_text.strip():
                    return fail("需要 watermark_text")
                out = resolve_output(src, output_path or None, suffix=".mp4")
                opacity = watermark_opacity / 255.0 if watermark_opacity > 1 else float(watermark_opacity)
                success, message = ffmpeg_ops.add_video_text_watermark(
                    ff, src, out, watermark_text,
                    font_size=font_size,
                    position=watermark_position,
                    opacity=opacity,
                )
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "vocal_separation":
                out = resolve_output(src, output_path or None, suffix=".mp4")
                path = vocal_separate_video(cfg, ff, src, out, model_key or "kim_vocal_2", vocal_keep)
                return ok({"output_path": str(path)})
            if action == "subtitle_remove":
                out = resolve_output(src, output_path or None, suffix=".mp4")
                ok2 = subtitle_remove_video(
                    cfg, src, out, model_key or "sttn_v1", subtitle_region,
                    left=left, top=top, right=right, bottom=bottom,
                )
                return ok({"output_path": str(out)}) if ok2 else fail("去字幕失败")
            if action == "interpolation":
                out = resolve_output(src, output_path or None, suffix=".mp4")
                meta = video_interpolate(
                    cfg,
                    ff,
                    src,
                    out,
                    multiplier,
                    model_key,
                    scene_detect=scene_detect,
                    target_fps=float(fps or 0.0),
                )
                return ok({"output_path": str(out), **(meta or {})})
            if action == "enhance":
                out = resolve_output(src, output_path or None, suffix=".mp4")
                meta = video_enhance(
                    cfg, ff, src, out,
                    model_key,
                    max_enhance_frames,
                    enhance_scale,
                )
                return ok({"output_path": str(out), **(meta or {})})
            if action == "subtitle":
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}.srt"
                import asyncio
                result = asyncio.run(generate_subtitle_srt(
                    cfg, ff, src, out, language, model_key,
                    target_lang=target_lang,
                    bilingual=bilingual,
                    burn_in=burn_in,
                ))
                return ok(result)
            if action == "media_info":
                from services.media_edit_service import MediaEditService
                info = MediaEditService(ff).probe_media_info(src)
                info.pop("raw", None)
                return ok(info)
            if action == "silence_remove":
                from services.media_edit_service import MediaEditService
                out = resolve_output(src, output_path or None)
                vad_svc = None
                if silence_mode == "vad":
                    from constants import DEFAULT_VAD_MODEL_KEY, VAD_MODELS
                    from services.vad_service import VADService
                    vad_svc = VADService(cfg.get_data_dir() / "models" / "vad")
                    vad_info = VAD_MODELS[DEFAULT_VAD_MODEL_KEY]
                    mp = vad_svc.get_model_dir(DEFAULT_VAD_MODEL_KEY) / vad_info.filename
                    if not mp.exists():
                        return fail("Silero VAD 模型未下载")
                    vad_svc.load_model(mp)
                res = MediaEditService(ff).remove_silence(
                    src, out, mode=silence_mode, noise_db=noise_db, min_silence=min_silence, vad_service=vad_svc,
                )
                return ok(res)
            if action == "to_gif":
                from services.media_edit_service import MediaEditService
                edit_svc = MediaEditService(ff)
                use_fps = fps if fps > 0 else 12.0
                if gif_mode == "webp":
                    out = resolve_output(src, output_path or None, suffix=".webp")
                    edit_svc.video_to_webp(src, out, fps=int(use_fps), width=width, start_time=start_time, duration=duration)
                    return ok({"output_path": str(out)})
                if gif_mode == "frames":
                    out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}_frames"
                    frames = edit_svc.extract_frames(src, out_dir, fps=use_fps)
                    return ok({"output_dir": str(out_dir), "count": len(frames)})
                if gif_mode == "thumbnail_grid":
                    out = resolve_output(src, output_path or None, suffix="_grid.jpg")
                    edit_svc.create_thumbnail_grid(src, out, cols=grid_cols, rows=grid_rows, tile_width=max(120, width))
                    return ok({"output_path": str(out)})
                out = resolve_output(src, output_path or None, suffix=".gif")
                edit_svc.video_to_gif(src, out, fps=int(use_fps), width=width, start_time=start_time, duration=duration)
                return ok({"output_path": str(out)})
            if action == "subtitle_tool":
                from services.media_pro_service import MediaProService
                fmt = (target_format if target_format in ("srt", "vtt", "ass", "lrc", "txt") else src.suffix.lstrip(".")) or "srt"
                out = resolve_output(src, output_path or None, suffix=f"_{sub_op}.{fmt}")
                if sub_op == "bilingual":
                    return ok(MediaProService.merge_bilingual_subtitles(src, resolve_input(secondary_path), out, target_format=fmt))
                if sub_op == "clean":
                    return ok(MediaProService.clean_subtitle(src, out, target_format=fmt))
                return ok(MediaProService.shift_subtitle(src, out, offset_seconds=float(offset_seconds), target_format=fmt))
            if action == "transform":
                from services.media_pro_service import MediaProService
                out = resolve_output(src, output_path or None)
                return ok(MediaProService(ff).transform_video(
                    src, out, crop=crop_box, rotate=int(rotate_deg), flip_h=flip_h, flip_v=flip_v, auto_crop=auto_crop,
                ))
            if action == "bgm_mix":
                from services.media_pro_service import MediaProService
                out = resolve_output(src, output_path or None)
                return ok(MediaProService(ff).mix_video_bgm(
                    src, resolve_input(secondary_path), out, mode=bgm_mode,
                    orig_volume=orig_volume, bgm_volume=bgm_volume, loop_bgm=loop_bgm,
                ))
            if action == "contact_sheet":
                from services.media_creative_service import MediaCreativeService
                out = resolve_output(src, output_path or None, suffix="_contact.jpg")
                return ok(MediaCreativeService(ff).generate_contact_sheet(
                    src, out, cols=int(grid_cols or 4), rows=int(grid_rows or 4), tile_width=int(width or 320),
                ))
            if action == "compose_fx":
                from services.media_creative_service import MediaCreativeService
                mc = MediaCreativeService(ff)
                src_b = resolve_input(secondary_path)
                out = resolve_output(src, output_path or None, suffix=f"_{compose_mode}.mp4")
                if compose_mode == "pip":
                    return ok(mc.compose_pip_video(src, src_b, out, position=pip_position))
                if compose_mode == "chromakey":
                    return ok(mc.chroma_key_video(src, src_b, out, key_color=key_color or "0x00FF00"))
                return ok(mc.compare_videos_split(src, src_b, out, layout=compose_mode, target_height=int(height or 720)))
            return fail(f"未知 action: {action}")
        except Exception as exc:
            return fail(str(exc))

    return mtools_video


def _mtools_subtitle_convert_impl():
    def mtools_subtitle_convert(
        input_path: Annotated[str, Field(default="", description="字幕文件绝对路径（与 subtitle_text 二选一）")] = "",
        subtitle_text: Annotated[str, Field(default="", description="SRT 格式字幕文本（与 input_path 二选一）")] = "",
        output_path: Annotated[str, Field(default="", description="输出路径；留空则自动生成到 MTools 输出目录")] = "",
        target_format: Annotated[
            Literal["srt", "vtt", "lrc", "ass", "txt"],
            Field(default="srt", description="目标字幕格式：srt / vtt / lrc / ass / txt"),
        ] = "srt",
    ) -> str:
        """字幕格式互转（文件或文本 → srt/vtt/lrc/ass/txt）。"""
        try:
            ext = f".{target_format}"
            if input_path:
                src = resolve_input(input_path)
                out = resolve_output(src, output_path or None, suffix=ext)
                convert_subtitle_file(src, out, target_format)
                return ok({"output_path": str(out)})
            if subtitle_text.strip():
                from utils.subtitle_utils import parse_srt, segments_to_ass, segments_to_lrc, segments_to_srt, segments_to_txt, segments_to_vtt
                segments = parse_srt(subtitle_text)
                converters = {"srt": segments_to_srt, "vtt": segments_to_vtt, "lrc": lambda s: segments_to_lrc(s), "ass": segments_to_ass, "txt": segments_to_txt}
                text = converters[target_format](segments)
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"subtitle.{target_format}"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(text, encoding="utf-8")
                return ok({"output_path": str(out), "content": text})
            return fail("请提供 input_path 或 subtitle_text")
        except Exception as exc:
            return fail(str(exc))

    return mtools_subtitle_convert
