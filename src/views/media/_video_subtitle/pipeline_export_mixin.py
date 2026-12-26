# -*- coding: utf-8 -*-
"""视频配字幕视图：SRT/ASS 字幕生成、异步识别流水线、FFmpeg 压制与模型生命周期释放。"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Callable, List, Optional, Dict, Any
import flet as ft
from components.model_controls import ModelToolView, attach_model_management, model_action
from utils import format_file_size, logger, get_unique_path
from ._compat import get_directory_path


class VideoSubtitlePipelineExportMixin:
    """视频配字幕视图：SRT/ASS 字幕生成、异步识别流水线、FFmpeg 压制与模型生命周期释放。"""

    def _on_output_mode_change(self) -> None:
        """输出模式变化事件。"""
        is_custom = self.output_mode.value == "custom"
        self.output_dir_field.disabled = not is_custom
        self.output_dir_btn.disabled = not is_custom
        self._page.update()

    async def _select_output_dir(self) -> None:
        """选择输出目录。"""
        folder_path = await get_directory_path(
            self._page, dialog_title="选择输出目录"
        )
        if folder_path:
            self.output_dir_field.value = folder_path
            self._page.update()

    def _on_export_subtitle_change(self, e: ft.ControlEvent) -> None:
        """导出字幕文件选项变更。"""
        export_subtitle = e.control.value
        self.config_service.set_config_value("video_subtitle_export_subtitle", export_subtitle)
        self.subtitle_format_dropdown.disabled = not export_subtitle
        self.only_subtitle_checkbox.disabled = not export_subtitle
        if not export_subtitle:
            self.only_subtitle_checkbox.value = False
            self.config_service.set_config_value("video_subtitle_only_subtitle", False)
        self._page.update()

    def _on_subtitle_format_change(self, e: ft.ControlEvent) -> None:
        """字幕格式选项变更。"""
        self.config_service.set_config_value("video_subtitle_format", e.control.value)

    def _on_only_subtitle_change(self, e: ft.ControlEvent) -> None:
        """仅导出字幕选项变更。"""
        self.config_service.set_config_value("video_subtitle_only_subtitle", e.control.value)

    def _generate_ass_style(self, video_width: int, video_height: int, file_path: Path = None) -> str:
        """生成 ASS 字幕样式。
        
        Args:
            video_width: 视频宽度
            video_height: 视频高度
            file_path: 视频文件路径（用于获取单独设置）
        
        Returns:
            ASS 样式字符串
        """
        # 获取该视频的设置
        if file_path:
            settings = self._get_video_settings(file_path)
        else:
            settings = self._get_video_settings(Path(""))  # 使用全局设置
        
        # 获取字体名称 - FFmpeg 需要使用字体的显示名称
        custom_font_path = settings.get("custom_font_path")
        font_display = settings.get("font_display", "")
        font_key = settings.get("font_key", "")
        
        logger.info(f"生成ASS样式 - font_key: {font_key}, font_display: {font_display}, custom_font_path: {custom_font_path}")
        
        if custom_font_path and Path(custom_font_path).exists():
            # 自定义字体：使用字体文件名（不含扩展名）作为字体名
            font_name = Path(custom_font_path).stem
            logger.info(f"使用自定义字体文件: {font_name}")
        else:
            # 系统字体：优先使用 font_key（字体名称），这通常是 FFmpeg 能识别的格式
            if font_key and font_key not in ["System", "system_default"]:
                font_name = font_key
            elif font_display and font_display not in ["系统默认"]:
                font_name = font_display
            else:
                font_name = "Microsoft YaHei"
            logger.info(f"使用系统字体: {font_name}")
        
        font_size = int(settings["font_size"])
        primary_color = settings["font_color"]
        outline_color = settings["outline_color"]
        outline_width = int(settings["outline_width"])
        position = settings["position"]
        margin = int(settings["margin"])
        
        # 字体粗细：normal=0, bold=1 (ASS格式中 Bold 字段)
        font_weight = settings["font_weight"]
        bold = 1 if font_weight == "bold" else 0
        
        # 位置对齐：底部=2, 顶部=8, 居中=5
        alignment_map = {"bottom": 2, "top": 8, "center": 5}
        alignment = alignment_map.get(position, 2)
        
        # MarginV 根据位置设置
        margin_v = margin
        
        style = f"""[Script Info]
Title: Auto Generated Subtitles
ScriptType: v4.00+
PlayResX: {video_width}
PlayResY: {video_height}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},{primary_color},&H000000FF,{outline_color},&H00000000,{bold},0,0,0,100,100,0,0,1,{outline_width},0,{alignment},10,10,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        return style

    def _segments_to_srt(self, segments: List[Dict[str, Any]]) -> str:
        """将分段结果转换为 SRT 格式字幕。
        
        Args:
            segments: 分段结果
        
        Returns:
            SRT 格式字幕内容
        """
        lines = []
        
        # 获取翻译模式
        translate_mode = self.translate_mode_dropdown.value if self.enable_translation else "replace"
        
        for i, segment in enumerate(segments, 1):
            text = segment.get('text', '').strip()
            if not text:
                continue
            
            start = segment.get('start', 0)
            end = segment.get('end', 0)
            
            # 格式化时间 (SRT 格式: 00:00:00,000)
            def format_srt_time(seconds: float) -> str:
                hours = int(seconds // 3600)
                minutes = int((seconds % 3600) // 60)
                secs = int(seconds % 60)
                millis = int((seconds % 1) * 1000)
                return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"
            
            start_str = format_srt_time(start)
            end_str = format_srt_time(end)
            
            # 获取翻译文本
            translated_text = segment.get('translated_text', '').strip()
            
            # 根据翻译模式生成字幕文本
            if self.enable_translation and translated_text:
                if translate_mode == "replace":
                    display_text = translated_text
                elif translate_mode == "bilingual":
                    display_text = f"{text}\n{translated_text}"
                elif translate_mode == "bilingual_top":
                    display_text = f"{translated_text}\n{text}"
                else:
                    display_text = text
            else:
                display_text = text
            
            lines.append(f"{i}")
            lines.append(f"{start_str} --> {end_str}")
            lines.append(display_text)
            lines.append("")  # 空行分隔
        
        return "\n".join(lines)

    def _segments_to_ass_events(self, segments: List[Dict[str, Any]], max_chars_per_line: int = 30) -> str:
        """将分段结果转换为 ASS 事件。
        
        Args:
            segments: 分段结果
            max_chars_per_line: 每行最大字符数（用于自动换行）
        
        Returns:
            ASS 事件字符串
        """
        events = []
        
        # 获取翻译模式
        translate_mode = self.translate_mode_dropdown.value if self.enable_translation else "replace"
        
        for segment in segments:
            text = segment['text'].strip()
            if not text:
                continue
            
            start = segment['start']
            end = segment['end']
            
            # 格式化时间
            start_str = self._format_ass_time(start)
            end_str = self._format_ass_time(end)
            
            # 获取翻译文本
            translated_text = segment.get('translated_text', '').strip()
            
            # 根据翻译模式生成字幕文本
            if self.enable_translation and translated_text:
                if translate_mode == "replace":
                    # 替换原文：只显示翻译
                    display_text = translated_text
                elif translate_mode == "bilingual":
                    # 双语字幕（原文在上，译文在下）
                    wrapped_original = self._wrap_text(text, max_chars_per_line)
                    wrapped_translated = self._wrap_text(translated_text, max_chars_per_line)
                    display_text = f"{wrapped_original}\\N{wrapped_translated}"
                elif translate_mode == "bilingual_top":
                    # 双语字幕（译文在上，原文在下）
                    wrapped_original = self._wrap_text(text, max_chars_per_line)
                    wrapped_translated = self._wrap_text(translated_text, max_chars_per_line)
                    display_text = f"{wrapped_translated}\\N{wrapped_original}"
                else:
                    display_text = self._wrap_text(text, max_chars_per_line)
            else:
                # 无翻译，使用原文
                display_text = self._wrap_text(text, max_chars_per_line)
            
            events.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{display_text}")
        
        return "\n".join(events)

    def _format_ass_time(self, seconds: float) -> str:
        """格式化 ASS 时间戳。"""
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        centisecs = int((seconds % 1) * 100)
        return f"{hours}:{minutes:02d}:{secs:02d}.{centisecs:02d}"

    def _wrap_text(self, text: str, max_chars: int) -> str:
        """自动换行文本。
        
        Args:
            text: 原始文本
            max_chars: 每行最大字符数
        
        Returns:
            使用 \\N 换行的文本
        """
        if len(text) <= max_chars:
            return text
        
        lines = []
        current_line = ""
        
        for char in text:
            current_line += char
            if len(current_line) >= max_chars:
                lines.append(current_line)
                current_line = ""
        
        if current_line:
            lines.append(current_line)
        
        return "\\N".join(lines)

    @model_action
    async def _start_processing(self, e=None) -> None:
        """开始处理。"""
        if self.is_processing or not self.selected_files:
            return

        # 检查输出目录
        output_dir = None
        if self.output_mode.value == "custom":
            if not self.output_dir_field.value:
                self._show_snackbar("请选择输出目录")
                return
            output_dir = Path(self.output_dir_field.value)
            if not output_dir.exists():
                output_dir.mkdir(parents=True, exist_ok=True)
        
        self.is_processing = True
        self.process_btn.content.disabled = True
        self.progress_bar.visible = True
        self.progress_text.visible = True
        self._page.update()
        
        await self._process_task_async(output_dir)

    async def _process_task_async(self, output_dir) -> None:
        """异步处理视频任务。"""
        import asyncio
        try:
            total = len(self.selected_files)
            
            for idx, file_path in enumerate(self.selected_files):
                self.progress_text.value = f"处理中: {file_path.name} ({idx + 1}/{total})"
                self.progress_bar.value = idx / total
                self._page.update()
                
                temp_audio = None
                temp_ass = None
                vocal_temp_dir = None
                try:
                    # 步骤1：提取音频
                    self.progress_text.value = f"[{idx + 1}/{total}] 提取音频..."
                    self._page.update()
                    
                    temp_audio = self.config_service.get_temp_dir() / f"temp_audio_{file_path.stem}.wav"
                    await asyncio.to_thread(self._extract_audio, file_path, temp_audio)
                    
                    # 步骤1.5：人声分离（如果启用）
                    audio_for_recognition = temp_audio
                    if self.use_vocal_separation and self.vocal_loaded:
                        self.progress_text.value = f"[{idx + 1}/{total}] 人声分离..."
                        self._page.update()
                        
                        try:
                            # 创建临时目录存放分离结果
                            vocal_temp_dir = self.config_service.get_temp_dir() / "video_subtitle_vocals" / f"{file_path.stem}_{idx}"
                            vocal_temp_dir.mkdir(parents=True, exist_ok=True)
                            
                            # 执行人声分离
                            vocals_path, _ = await asyncio.to_thread(
                                self.vocal_service.separate,
                                temp_audio,
                                vocal_temp_dir,
                                output_format='wav',
                            )
                            
                            audio_for_recognition = vocals_path
                            logger.info(f"人声分离完成: {temp_audio} -> {vocals_path}")
                        except Exception as e:
                            logger.warning(f"人声分离失败，使用原始音频: {e}")
                            audio_for_recognition = temp_audio
                    
                    # 步骤2：语音识别（使用轮询获取进度）
                    self.progress_text.value = f"[{idx + 1}/{total}] 语音识别中..."
                    self._page.update()
                    
                    self._task_finished = False
                    self._pending_progress = None
                    
                    _idx = idx  # 捕获循环变量
                    _total = total
                    
                    def recognition_progress(message: str, progress: float):
                        self._pending_progress = (
                            f"[{_idx + 1}/{_total}] {message}",
                            (_idx + progress * 0.5) / _total
                        )
                    
                    async def _poll_recognition():
                        while not self._task_finished:
                            if self._pending_progress:
                                text_val, bar_val = self._pending_progress
                                self._pending_progress = None
                                self.progress_text.value = text_val
                                self.progress_bar.value = bar_val
                                try:
                                    self._page.update()
                                except Exception:
                                    pass
                            await asyncio.sleep(0.3)
                    
                    poll_task = asyncio.create_task(_poll_recognition())
                    try:
                        segments = await asyncio.to_thread(
                            self.speech_service.recognize_with_timestamps,
                            audio_for_recognition,
                            progress_callback=recognition_progress
                        )
                    finally:
                        self._task_finished = True
                        await poll_task
                    
                    if not segments:
                        logger.error(f"语音识别失败: {file_path}")
                        continue
                    
                    # 步骤2.5：AI 修复字幕（如果启用，使用轮询获取进度）
                    if self.use_ai_fix and self.ai_fix_service.is_configured():
                        self.progress_text.value = f"[{idx + 1}/{total}] AI 修复字幕..."
                        self._page.update()
                        
                        try:
                            self._task_finished = False
                            self._pending_progress = None
                            
                            def ai_fix_progress(msg, prog):
                                self._pending_progress = (
                                    f"[{_idx + 1}/{_total}] {msg}",
                                    None
                                )
                            
                            async def _poll_ai_fix():
                                while not self._task_finished:
                                    if self._pending_progress:
                                        text_val, _ = self._pending_progress
                                        self._pending_progress = None
                                        self.progress_text.value = text_val
                                        try:
                                            self._page.update()
                                        except Exception:
                                            pass
                                    await asyncio.sleep(0.3)
                            
                            poll_task = asyncio.create_task(_poll_ai_fix())
                            try:
                                segments = await asyncio.to_thread(
                                    self.ai_fix_service.fix_segments,
                                    segments,
                                    language="auto",
                                    progress_callback=ai_fix_progress
                                )
                            finally:
                                self._task_finished = True
                                await poll_task
                            logger.info(f"AI 修复完成: {file_path.name}")
                        except Exception as e:
                            logger.warning(f"AI 修复失败，使用原始结果: {e}")
                    
                    # 步骤3：获取视频信息
                    video_info = await asyncio.to_thread(self.ffmpeg_service.safe_probe, str(file_path))
                    if not video_info:
                        logger.error(f"无法获取视频信息: {file_path}")
                        continue
                    
                    video_stream = next(
                        (s for s in video_info.get('streams', []) if s.get('codec_type') == 'video'),
                        None
                    )
                    if not video_stream:
                        logger.error(f"未找到视频流: {file_path}")
                        continue
                    
                    video_width = video_stream.get('width', 1920)
                    video_height = video_stream.get('height', 1080)
                    
                    # 步骤3.5：如果启用翻译，进行翻译（已是异步，直接 await）
                    if self.enable_translation:
                        self.progress_text.value = f"[{idx + 1}/{total}] 翻译字幕..."
                        self._page.update()
                        
                        def translate_progress(current, total_items, msg):
                            self.progress_text.value = f"[{_idx + 1}/{_total}] {msg}"
                            try:
                                self._page.update()
                            except Exception:
                                pass
                        
                        segments = await self._translate_segments(
                            segments, 
                            self.target_language,
                            translate_progress
                        )
                    
                    # 获取该视频的设置
                    video_settings = self._get_video_settings(file_path)
                    
                    # 计算每行最大字符数
                    font_size = int(video_settings["font_size"])
                    max_width_pct = int(video_settings["max_width"])
                    estimated_char_width = font_size * 0.6  # 估算字符宽度
                    max_line_width = video_width * max_width_pct / 100
                    max_chars_per_line = int(max_line_width / estimated_char_width)
                    max_chars_per_line = max(10, min(max_chars_per_line, 50))  # 限制范围
                    
                    # 步骤4：生成 ASS 字幕
                    self.progress_text.value = f"[{idx + 1}/{total}] 生成字幕..."
                    self._page.update()
                    
                    ass_style = self._generate_ass_style(video_width, video_height, file_path)
                    ass_events = self._segments_to_ass_events(segments, max_chars_per_line)
                    ass_content = ass_style + ass_events
                    
                    temp_ass = self.config_service.get_temp_dir() / f"temp_subtitle_{file_path.stem}.ass"
                    with open(temp_ass, 'w', encoding='utf-8') as f:
                        f.write(ass_content)
                    
                    # 步骤4.5：导出字幕文件（如果启用）
                    export_subtitle = self.export_subtitle_checkbox.value
                    only_subtitle = self.only_subtitle_checkbox.value
                    subtitle_format = self.subtitle_format_dropdown.value
                    
                    if export_subtitle:
                        self.progress_text.value = f"[{idx + 1}/{total}] 导出字幕文件..."
                        self._page.update()
                        
                        if output_dir:
                            subtitle_dir = output_dir
                        else:
                            subtitle_dir = file_path.parent
                        
                        # 根据全局设置决定是否添加序号
                        add_sequence = self.config_service.get_config_value("output_add_sequence", False)
                        
                        # 使用系统默认编码，避免乱码
                        import locale
                        system_encoding = locale.getpreferredencoding(False)
                        
                        if subtitle_format == "ass":
                            # 导出 ASS 格式
                            subtitle_path = subtitle_dir / f"{file_path.stem}.ass"
                            subtitle_path = get_unique_path(subtitle_path, add_sequence=add_sequence)
                            try:
                                with open(subtitle_path, 'w', encoding=system_encoding) as f:
                                    f.write(ass_content)
                            except UnicodeEncodeError:
                                # 如果系统编码无法编码某些字符，回退到 UTF-8
                                with open(subtitle_path, 'w', encoding='utf-8') as f:
                                    f.write(ass_content)
                                logger.warning(f"系统编码({system_encoding})无法编码某些字符，已使用UTF-8编码")
                            logger.info(f"已导出 ASS 字幕: {subtitle_path} (编码: {system_encoding})")
                        else:
                            # 导出 SRT 格式
                            subtitle_path = subtitle_dir / f"{file_path.stem}.srt"
                            subtitle_path = get_unique_path(subtitle_path, add_sequence=add_sequence)
                            srt_content = self._segments_to_srt(segments)
                            try:
                                with open(subtitle_path, 'w', encoding=system_encoding) as f:
                                    f.write(srt_content)
                            except UnicodeEncodeError:
                                # 如果系统编码无法编码某些字符，回退到 UTF-8
                                with open(subtitle_path, 'w', encoding='utf-8') as f:
                                    f.write(srt_content)
                                logger.warning(f"系统编码({system_encoding})无法编码某些字符，已使用UTF-8编码")
                            logger.info(f"已导出 SRT 字幕: {subtitle_path} (编码: {system_encoding})")
                    
                    # 步骤5：烧录字幕到视频（如果不是"仅导出字幕"模式）
                    if not only_subtitle:
                        self.progress_text.value = f"[{idx + 1}/{total}] 烧录字幕..."
                        self.progress_bar.value = (idx + 0.7) / total
                        self._page.update()
                        
                        if output_dir:
                            output_path = output_dir / f"{file_path.stem}_subtitled.mp4"
                        else:
                            output_path = file_path.parent / f"{file_path.stem}_subtitled.mp4"
                        
                        # 根据全局设置决定是否添加序号
                        add_sequence = self.config_service.get_config_value("output_add_sequence", False)
                        output_path = get_unique_path(output_path, add_sequence=add_sequence)
                        
                        # 获取字体目录（如果使用外部字体）
                        font_dir = None
                        custom_font_path = video_settings.get("custom_font_path")
                        if custom_font_path and Path(custom_font_path).exists():
                            font_dir = str(Path(custom_font_path).parent)
                        
                        await asyncio.to_thread(self._burn_subtitles, file_path, temp_ass, output_path, font_dir)
                        logger.info(f"处理完成: {output_path}")
                    else:
                        logger.info(f"仅导出字幕完成: {file_path.name}")
                    
                except Exception as ex:
                    logger.error(f"处理文件失败 {file_path}: {ex}", exc_info=True)
                    continue
                finally:
                    # 清理临时文件（无论成功、跳过还是异常都回收）
                    for tmp_file in (temp_audio, temp_ass):
                        if tmp_file is not None:
                            try:
                                tmp_file.unlink(missing_ok=True)
                            except Exception:
                                pass
                    if vocal_temp_dir is not None and vocal_temp_dir.exists():
                        try:
                            import shutil
                            shutil.rmtree(vocal_temp_dir, ignore_errors=True)
                            logger.debug(f"已清理人声分离临时目录: {vocal_temp_dir}")
                        except Exception:
                            pass
            
            self.progress_text.value = f"处理完成，共处理 {total} 个文件"
            self.progress_bar.value = 1.0
            self._page.update()
            
        except Exception as e:
            logger.error(f"处理失败: {e}", exc_info=True)
            self.progress_text.value = f"处理失败: {str(e)}"
            self._page.update()
        finally:
            self.is_processing = False
            self.process_btn.content.disabled = False
            self._update_process_button()
            self._page.update()

    def _extract_audio(self, video_path: Path, audio_path: Path) -> None:
        """从视频中提取音频。"""
        import ffmpeg
        
        ffmpeg_path = self.ffmpeg_service.get_ffmpeg_path()
        
        stream = ffmpeg.input(str(video_path))
        stream = ffmpeg.output(stream, str(audio_path), acodec='pcm_s16le', ar='16000', ac=1)
        stream = stream.global_args('-hide_banner', '-loglevel', 'error')
        
        ffmpeg.run(stream, cmd=ffmpeg_path, overwrite_output=True)

    def _burn_subtitles(self, video_path: Path, ass_path: Path, output_path: Path, font_dir: str = None) -> None:
        """将字幕烧录到视频中。
        
        Args:
            video_path: 输入视频路径
            ass_path: ASS 字幕文件路径
            output_path: 输出视频路径
            font_dir: 字体目录（用于外部字体）
        """
        import ffmpeg
        from services.ffmpeg_service import escape_ffmpeg_filter_path
        
        ffmpeg_path = self.ffmpeg_service.get_ffmpeg_path()
        
        # 使用 ass 滤镜烧录字幕（遵循 FFmpeg 两级转义规则，兼容引号/方括号/冒号/空格）
        ass_path_escaped = escape_ffmpeg_filter_path(ass_path)
        
        # 构建 ass 滤镜参数
        if font_dir:
            # 指定字体目录，让 FFmpeg 能找到外部字体
            font_dir_escaped = escape_ffmpeg_filter_path(font_dir)
            vf_filter = f"ass={ass_path_escaped}:fontsdir={font_dir_escaped}"
            logger.info(f"使用字体目录: {font_dir}")
        else:
            vf_filter = f"ass={ass_path_escaped}"
        
        stream = ffmpeg.input(str(video_path))
        stream = ffmpeg.output(
            stream,
            str(output_path),
            vf=vf_filter,
            acodec='copy',
            vcodec='libx264',
            preset='medium',
            crf=23,
        )
        stream = stream.global_args('-hide_banner', '-loglevel', 'error')
        
        ffmpeg.run(stream, cmd=ffmpeg_path, overwrite_output=True)

    def _release_sessions(self):
        self.speech_service.unload_model()
        self.vad_service.cleanup()
        self.vocal_service.unload_model()
        self.model_loaded = self.vad_loaded = self.vocal_loaded = False

    async def prepare_models(self):
        import asyncio
        if not self.model_loaded:
            await self._load_model_async()
            if not self.model_loaded:
                raise RuntimeError(self.model_status_text.value)
        if self.use_vad and not self.vad_loaded:
            await self._load_vad_model_async()
            if not self.vad_loaded:
                raise RuntimeError(self.vad_status_text.value)
        if self.use_vocal_separation and not self.vocal_loaded:
            await self._load_vocal_model_async()
            if not self.vocal_loaded:
                raise RuntimeError(self.vocal_status_text.value)
        if self.use_punctuation and not self.speech_service.is_punctuation_model_loaded():
            from constants.model_config import DEFAULT_PUNCTUATION_MODEL_KEY, PUNCTUATION_MODELS
            info = PUNCTUATION_MODELS[DEFAULT_PUNCTUATION_MODEL_KEY]
            directory = self.config_service.get_data_dir() / "models" / "punctuation" / info.name
            await asyncio.to_thread(self.speech_service.load_punctuation_model, directory)

    def _dispose_tool(self) -> None:
        """清理视图资源，释放内存。"""
        import gc
        # 清理文件列表
        if hasattr(self, 'selected_files'):
            self.selected_files.clear()
        # 卸载语音识别模型
        if hasattr(self, 'speech_service') and self.speech_service:
            self.speech_service.unload_model()
        # 清除回调引用，打破循环引用
        self.on_back = None
        # 清除 UI 内容
        self.content = None
        gc.collect()
