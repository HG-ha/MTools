# -*- coding: utf-8 -*-
"""视频配字幕视图：实时字幕样式渲染预览与单视频独立参数配置弹窗。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, List, Optional, Dict, Any
import flet as ft
from components.workspace_ui import workspace_dropdown, workspace_text_field
from constants import (
    BORDER_RADIUS_MEDIUM,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PADDING_LARGE,
    WHISPER_MODELS,
    SENSEVOICE_MODELS,
    DEFAULT_WHISPER_MODEL_KEY,
    DEFAULT_SENSEVOICE_MODEL_KEY,
    DEFAULT_VAD_MODEL_KEY,
    DEFAULT_VOCAL_MODEL_KEY,
    VAD_MODELS,
    VOCAL_SEPARATION_MODELS,
    SenseVoiceModelInfo,
    WhisperModelInfo,
)
from utils import format_file_size, logger, get_unique_path
from utils.lifecycle import close_dialog, is_control_mounted
from ._compat import pick_files


class VideoSubtitlePreviewSettingsMixin:
    """视频配字幕视图：实时字幕样式渲染预览与单视频独立参数配置弹窗。"""

    @staticmethod
    def _ass_color_to_hex(ass_color: str, fallback: str = "#FFFFFF") -> str:
        raw = (ass_color or "").replace("&H", "").replace("&h", "").strip()
        if len(raw) == 6:
            try:
                b, g, r = raw[0:2], raw[2:4], raw[4:6]
                int(r + g + b, 16)
                return f"#{r}{g}{b}"
            except ValueError:
                pass
        return fallback

    def _on_style_preview_change(self, e=None) -> None:
        self._refresh_live_style_preview(update_ui=True)

    def _refresh_live_style_preview(self, update_ui: bool = True) -> None:
        """将字号、颜色、描边、粗细、对齐位置、边距和最大宽度实时同步到 16:9 视频画面预览窗。"""
        if not hasattr(self, "font_preview_text"):
            return
        from components.app_theme import resolve_effective_font_family
        try:
            raw_size = int(float((self.font_size_field.value or "24").strip() or "24"))
        except ValueError:
            raw_size = 24
        # 171px 高度预览框约等于 480p~720p 视频画幅的 1/2.5 比例缩放
        scaled_size = max(9.0, min(40.0, round(raw_size * 0.52, 1)))

        weight_key = self.font_weight_dropdown.value or "normal"
        if weight_key == "bold":
            fw = ft.FontWeight.W_700
        elif weight_key == "light":
            fw = ft.FontWeight.W_300
        else:
            fw = ft.FontWeight.W_500

        fg_hex = self._ass_color_to_hex(self.font_color_dropdown.value or "&HFFFFFF", "#FFFFFF")
        outline_hex = self._ass_color_to_hex(self.outline_color_dropdown.value or "&H000000", "#000000")
        try:
            outline_px = max(0, min(6, int(self.outline_width_dropdown.value or "2")))
        except ValueError:
            outline_px = 2

        shadows: list[ft.BoxShadow] = []
        if outline_px > 0:
            off = max(0.8, round(outline_px * 0.7, 1))
            for dx, dy in ((-off, -off), (off, -off), (-off, off), (off, off)):
                shadows.append(ft.BoxShadow(blur_radius=max(0.5, outline_px * 0.4), color=outline_hex, offset=ft.Offset(dx, dy)))

        eff_font = resolve_effective_font_family(self.current_font_key)
        self.font_preview_text.size = scaled_size
        self.font_preview_text.weight = fw
        self.font_preview_text.color = fg_hex
        self.font_preview_text.font_family = eff_font
        self.font_preview_text.style = ft.TextStyle(shadow=shadows, font_family=eff_font)

        pos = self.position_dropdown.value or "bottom"
        try:
            raw_margin = max(0, min(300, int(float((self.margin_field.value or "20").strip() or "20"))))
        except ValueError:
            raw_margin = 20
        scaled_margin = max(2, min(72, int(round(raw_margin * 0.42))))

        if pos == "top":
            self._font_preview_stage.alignment = ft.Alignment.TOP_CENTER
            self._font_preview_stage.padding = ft.Padding.only(left=6, right=6, top=scaled_margin, bottom=4)
        elif pos == "center":
            self._font_preview_stage.alignment = ft.Alignment.CENTER
            self._font_preview_stage.padding = ft.Padding.symmetric(horizontal=6, vertical=4)
        else:
            self._font_preview_stage.alignment = ft.Alignment.BOTTOM_CENTER
            self._font_preview_stage.padding = ft.Padding.only(left=6, right=6, top=4, bottom=scaled_margin)

        try:
            max_w_pct = max(20, min(100, int(float((self.max_width_field.value or "80").strip() or "80"))))
        except ValueError:
            max_w_pct = 80
        self._font_preview_sub_box.width = max(60, int(round(292 * max_w_pct / 100.0)))

        if getattr(self, "enable_translation", False) and hasattr(self, "translate_mode_dropdown"):
            tmode = self.translate_mode_dropdown.value
            if tmode == "bilingual":
                self.font_preview_text.value = "这是字幕实时预览效果\nLive Subtitle Style Preview"
            elif tmode == "bilingual_top":
                self.font_preview_text.value = "Live Subtitle Style Preview\n这是字幕实时预览效果"
            else:
                self.font_preview_text.value = "字幕实时预览 Subtitle Preview 123"
        else:
            self.font_preview_text.value = "字幕实时预览 Subtitle Preview 123"

        if update_ui:
            try:
                if is_control_mounted(self):
                    self.font_preview.update()
            except Exception:
                pass

    def _preview_subtitle_effect(self, file_path: Path) -> None:
        """预览字幕效果。
        
        提取视频第一帧并在上面渲染当前字幕样式。
        
        Args:
            file_path: 视频文件路径
        """
        import cv2
        import base64
        import numpy as np
        
        try:
            # 打开视频获取第一帧
            cap = cv2.VideoCapture(str(file_path))
            try:
                if not cap.isOpened():
                    self._show_snackbar("无法打开视频文件")
                    return
                ret, frame = cap.read()
            finally:
                cap.release()
            
            if not ret or frame is None:
                self._show_snackbar("无法读取视频帧")
                return
            
            # 获取视频尺寸
            height, width = frame.shape[:2]
            
            # 获取该视频的字幕设置（优先使用单独设置）
            settings = self._get_video_settings(file_path)
            
            # 准备字幕样式参数
            font_size = int(settings["font_size"])
            position = settings["position"]
            margin = int(settings["margin"])
            max_width_percent = int(settings["max_width"])
            outline_width = int(settings["outline_width"])
            font_weight = settings["font_weight"]
            is_bold = font_weight == "bold"
            custom_font_path = settings.get("custom_font_path")
            font_key = settings["font_key"]
            font_display = settings["font_display"]
            font_color = settings["font_color"]
            outline_color = settings["outline_color"]
            
            # 解析颜色（ASS 格式 &HBBGGRR 转 BGR）
            def parse_ass_color(ass_color: str) -> tuple:
                """将 ASS 颜色转换为 BGR。"""
                color_hex = ass_color.replace("&H", "").replace("&h", "")
                if len(color_hex) == 6:
                    b = int(color_hex[0:2], 16)
                    g = int(color_hex[2:4], 16)
                    r = int(color_hex[4:6], 16)
                    return (b, g, r)
                return (255, 255, 255)
            
            font_color_bgr = parse_ass_color(font_color)
            outline_color_bgr = parse_ass_color(outline_color)
            
            # 示例字幕文本（根据翻译设置显示不同内容）
            if self.enable_translation:
                translate_mode = self.translate_mode_dropdown.value
                if translate_mode == "replace":
                    sample_text = "This is a subtitle preview"  # 只显示译文
                elif translate_mode == "bilingual":
                    sample_text = "这是字幕预览效果\nThis is a subtitle preview"
                elif translate_mode == "bilingual_top":
                    sample_text = "This is a subtitle preview\n这是字幕预览效果"
                else:
                    sample_text = "这是字幕预览效果 Subtitle Preview"
            else:
                sample_text = "这是字幕预览效果 Subtitle Preview"
            
            # 计算最大字符数（用于换行演示）
            estimated_char_width = font_size * 0.6
            max_line_width = width * max_width_percent / 100
            max_chars = int(max_line_width / estimated_char_width)
            max_chars = max(10, min(max_chars, 50))
            
            # 先按 \n 分割，再对每段进行自动换行
            lines = []
            raw_lines = sample_text.split('\n')
            for raw_line in raw_lines:
                if len(raw_line) > max_chars:
                    current_line = ""
                    for char in raw_line:
                        current_line += char
                        if len(current_line) >= max_chars:
                            lines.append(current_line)
                            current_line = ""
                    if current_line:
                        lines.append(current_line)
                else:
                    lines.append(raw_line)
            
            # 使用 OpenCV 渲染文字（使用 putText，支持有限）
            # 注意：OpenCV 的 putText 对中文支持有限，这里使用 PIL 来渲染
            try:
                from PIL import Image, ImageDraw, ImageFont
                
                # 转换为 PIL Image
                frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                pil_image = Image.fromarray(frame_rgb)
                draw = ImageDraw.Draw(pil_image)
                
                # 尝试加载字体
                try:
                    if custom_font_path:
                        font = ImageFont.truetype(custom_font_path, font_size)
                    else:
                        # 尝试加载系统字体
                        font_name = font_key
                        # Windows 字体路径
                        import platform
                        if platform.system() == "Windows":
                            import os
                            font_paths = [
                                os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Fonts", f"{font_name}.ttf"),
                                os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Fonts", f"{font_name}.ttc"),
                                os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Fonts", "msyh.ttc"),  # 微软雅黑
                                os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Fonts", "simhei.ttf"),  # 黑体
                            ]
                            font = None
                            for fp in font_paths:
                                if os.path.exists(fp):
                                    try:
                                        font = ImageFont.truetype(fp, font_size)
                                        break
                                    except Exception:
                                        continue
                            if font is None:
                                font = ImageFont.load_default()
                        else:
                            font = ImageFont.truetype(font_name, font_size)
                except Exception:
                    font = ImageFont.load_default()
                
                # 计算文本位置（双语字幕使用自定义行距）
                base_line_height = font_size + 4
                # 如果是双语字幕，使用用户设置的行距
                if self.enable_translation and self.translate_mode_dropdown.value in ["bilingual", "bilingual_top"]:
                    line_height = font_size + self.bilingual_line_spacing
                else:
                    line_height = base_line_height
                total_text_height = line_height * len(lines)
                
                if position == "bottom":
                    y_start = height - margin - total_text_height
                elif position == "top":
                    y_start = margin
                else:  # center
                    y_start = (height - total_text_height) // 2
                
                # 渲染每行文字
                for i, line in enumerate(lines):
                    # 计算文本宽度以居中
                    try:
                        bbox = draw.textbbox((0, 0), line, font=font)
                        text_width = bbox[2] - bbox[0]
                    except Exception:
                        text_width = len(line) * font_size
                    
                    x = (width - text_width) // 2
                    y = y_start + i * line_height
                    
                    # 绘制描边（通过在多个方向绘制文字）
                    outline_rgb = (outline_color_bgr[2], outline_color_bgr[1], outline_color_bgr[0])
                    font_rgb = (font_color_bgr[2], font_color_bgr[1], font_color_bgr[0])
                    
                    # 只有描边宽度>0时才绘制描边
                    if outline_width > 0:
                        for dx in range(-outline_width, outline_width + 1):
                            for dy in range(-outline_width, outline_width + 1):
                                if dx != 0 or dy != 0:
                                    draw.text((x + dx, y + dy), line, font=font, fill=outline_rgb)
                    
                    # 绘制文字
                    draw.text((x, y), line, font=font, fill=font_rgb)
                    
                    # 模拟粗体效果（绘制两次，偏移1像素）
                    if is_bold:
                        draw.text((x + 1, y), line, font=font, fill=font_rgb)
                
                # 转回 OpenCV 格式
                frame = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
                
            except ImportError:
                # 如果没有 PIL，使用简单的 OpenCV 渲染（不支持中文）
                font_color_bgr_tuple = font_color_bgr
                font_scale = font_size / 24
                
                if position == "bottom":
                    y_pos = height - margin
                elif position == "top":
                    y_pos = margin + font_size
                else:
                    y_pos = height // 2
                
                # 计算文本宽度以居中
                text_size = cv2.getTextSize(sample_text, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 2)[0]
                x_pos = (width - text_size[0]) // 2
                
                # 绘制描边
                cv2.putText(frame, sample_text, (x_pos, y_pos), cv2.FONT_HERSHEY_SIMPLEX,
                           font_scale, outline_color_bgr, outline_width * 2 + 2, cv2.LINE_AA)
                # 绘制文字
                cv2.putText(frame, sample_text, (x_pos, y_pos), cv2.FONT_HERSHEY_SIMPLEX,
                           font_scale, font_color_bgr_tuple, 2, cv2.LINE_AA)
            
            # 获取页面尺寸，计算最大预览尺寸（留出边距）
            page_width = self._page.width or 1200
            page_height = self._page.height or 800
            max_preview_width = int(page_width - 100)
            max_preview_height = int(page_height - 200)
            
            # 缩放预览图
            scale = min(max_preview_width / width, max_preview_height / height, 1.0)
            if scale < 1.0:
                new_width = int(width * scale)
                new_height = int(height * scale)
                frame = cv2.resize(frame, (new_width, new_height), interpolation=cv2.INTER_AREA)
            else:
                new_width = width
                new_height = height
            
            # 转换为 base64 用于显示
            _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
            img_base64 = base64.b64encode(buffer).decode('utf-8')
            
            # 显示预览对话框（接近全屏）
            dialog_width = min(new_width + 60, page_width - 40)
            dialog_height = min(new_height + 150, page_height - 40)
            
            preview_dialog = ft.AlertDialog(
                title=ft.Row([
                    ft.Text("字幕效果预览", size=18, weight=ft.FontWeight.W_500),
                    ft.Container(expand=True),
                    ft.IconButton(
                        icon=ft.Icons.CLOSE,
                        on_click=lambda e: self._close_preview_dialog(preview_dialog),
                    ),
                ]),
                content=ft.Container(
                    content=ft.Column([
                        ft.Container(
                            content=ft.Image(
                                src=img_base64,
                                fit=ft.BoxFit.CONTAIN,
                                width=new_width,
                                height=new_height,
                            ),
                            alignment=ft.Alignment.CENTER,
                        ),
                        ft.Container(height=PADDING_SMALL),
                        ft.Row([
                            ft.Text(
                                f"📹 {file_path.name}",
                                size=13,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                            ft.Container(expand=True),
                            ft.Text(
                                f"字体: {font_display} | 字号: {font_size} | 位置: {position}",
                                size=13,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                        ]),
                    ], horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                    width=dialog_width - 40,
                    padding=PADDING_MEDIUM,
                ),
                modal=True,
                shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
            )
            
            self._page.show_dialog(preview_dialog)
            
        except Exception as ex:
            logger.error(f"预览字幕效果失败: {ex}", exc_info=True)
            self._show_snackbar(f"预览失败: {str(ex)}")

    def _close_preview_dialog(self, dialog: ft.AlertDialog) -> None:
        """关闭预览对话框。"""
        close_dialog(self._page, dialog)

    def _get_video_settings(self, file_path: Path) -> Dict[str, Any]:
        """获取视频的字幕设置（如果有自定义设置则使用，否则使用全局设置）。"""
        file_key = str(file_path)
        if file_key in self.video_settings:
            return self.video_settings[file_key]
        
        # 返回当前全局设置
        return {
            "font_key": self.current_font_key,
            "font_display": self.current_font_display,
            "custom_font_path": self.custom_font_path,
            "font_size": self.font_size_field.value or "24",
            "font_weight": self.font_weight_dropdown.value or "normal",
            "font_color": self.font_color_dropdown.value or "&HFFFFFF",
            "outline_width": self.outline_width_dropdown.value or "2",
            "outline_color": self.outline_color_dropdown.value or "&H000000",
            "position": self.position_dropdown.value or "bottom",
            "margin": self.margin_field.value or "20",
            "max_width": self.max_width_field.value or "80",
        }

    def _open_video_settings_dialog(self, file_path: Path) -> None:
        """打开单个视频的字幕设置对话框（带实时预览）。"""
        import cv2
        import base64
        import numpy as np
        
        file_key = str(file_path)
        
        # 获取当前设置
        settings = self._get_video_settings(file_path)
        
        # 获取视频信息
        cap = cv2.VideoCapture(str(file_path))
        try:
            if not cap.isOpened():
                self._show_snackbar("无法打开视频文件")
                return
            
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            fps = cap.get(cv2.CAP_PROP_FPS) or 30
            duration = total_frames / fps if fps > 0 else 0
            video_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            video_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            
            # 读取第一帧
            ret, first_frame = cap.read()
        finally:
            cap.release()
        
        if not ret or first_frame is None:
            self._show_snackbar("无法读取视频帧")
            return
        
        # 存储当前帧用于预览更新
        current_frame = [first_frame.copy()]  # 使用列表以便在闭包中修改
        current_time = [0.0]
        
        # 计算页面尺寸，动态调整预览区域大小（接近全屏）
        page_width = self._page.width or 1200
        page_height = self._page.height or 800
        
        # 对话框尺寸（留出边距）
        dialog_width = int(page_width - 80)
        dialog_height = int(page_height - 100)
        
        # 设置面板宽度（增大以容纳更多控件）
        settings_panel_width = 400
        
        # 预览区域尺寸（对话框宽度 - 设置面板 - 边距）
        preview_panel_width = dialog_width - settings_panel_width - 100
        preview_panel_height = dialog_height - 180
        
        # 根据视频比例计算预览图像尺寸
        video_aspect = video_width / video_height if video_height > 0 else 16/9
        preview_max_width = preview_panel_width - 20
        preview_max_height = preview_panel_height - 100
        
        if preview_max_width / video_aspect <= preview_max_height:
            preview_img_width = preview_max_width
            preview_img_height = int(preview_max_width / video_aspect)
        else:
            preview_img_height = preview_max_height
            preview_img_width = int(preview_max_height * video_aspect)
        
        # 预览图像控件
        preview_image = ft.Image(
            "",
            fit=ft.BoxFit.CONTAIN,
            width=preview_img_width,
            height=preview_img_height,
        )
        
        # 时间显示
        time_text = ft.Text(
            f"00:00 / {int(duration // 60):02d}:{int(duration % 60):02d}",
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 进度条
        time_slider = ft.Slider(
            min=0,
            max=max(1, duration),
            value=0,
            label="{value:.1f}s",
            expand=True,
        )
        
        def render_preview():
            """渲染当前帧的字幕预览。"""
            try:
                from PIL import Image, ImageDraw, ImageFont
                
                frame = current_frame[0].copy()
                h, w = frame.shape[:2]
                
                # 获取当前设置值
                font_size = int(font_size_field.value or "24")
                position = position_dropdown.value or "bottom"
                margin = int(margin_field.value or "20")
                outline_width = int(outline_width_dropdown.value or "2")
                is_bold = font_weight_dropdown.value == "bold"
                
                # 颜色解析
                def parse_color(c):
                    c = c.replace("&H", "").replace("&h", "")
                    if len(c) == 6:
                        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
                    return (255, 255, 255)
                
                font_color = parse_color(current_font_color[0] or "&HFFFFFF")
                outline_color = parse_color(current_outline_color[0] or "&H000000")
                
                # 转为 RGB
                font_rgb = (font_color[2], font_color[1], font_color[0])
                outline_rgb = (outline_color[2], outline_color[1], outline_color[0])
                
                # 示例文本（根据翻译设置显示不同内容）
                if self.enable_translation:
                    translate_mode = self.translate_mode_dropdown.value
                    if translate_mode == "replace":
                        sample_text = "This is a subtitle preview text"
                    elif translate_mode == "bilingual":
                        sample_text = "这是字幕预览效果\nThis is a subtitle preview"
                    elif translate_mode == "bilingual_top":
                        sample_text = "This is a subtitle preview\n这是字幕预览效果"
                    else:
                        sample_text = "这是一段较长的字幕预览效果文本 This is a subtitle preview text"
                else:
                    sample_text = "这是一段较长的字幕预览效果文本 This is a subtitle preview text"
                
                # 获取最大宽度百分比
                max_width_pct = int(max_width_field.value or "80")
                max_line_width = w * max_width_pct / 100
                
                # 使用 PIL 渲染
                frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                pil_image = Image.fromarray(frame_rgb)
                draw = ImageDraw.Draw(pil_image)
                
                # 加载字体（使用当前选择的字体）
                try:
                    font_path = current_custom_font_path[0]
                    if font_path and os.path.exists(font_path):
                        font = ImageFont.truetype(font_path, font_size)
                    else:
                        font_paths = [
                            os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Fonts", "msyh.ttc"),
                            os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Fonts", "simhei.ttf"),
                        ]
                        font = None
                        for fp in font_paths:
                            if os.path.exists(fp):
                                try:
                                    font = ImageFont.truetype(fp, font_size)
                                    break
                                except Exception:
                                    continue
                        if font is None:
                            font = ImageFont.load_default()
                except Exception:
                    font = ImageFont.load_default()
                
                # 自动换行
                def wrap_text_by_width(text, font, max_width):
                    """根据最大宽度自动换行。"""
                    lines = []
                    current_line = ""
                    for char in text:
                        test_line = current_line + char
                        try:
                            bbox = draw.textbbox((0, 0), test_line, font=font)
                            line_width = bbox[2] - bbox[0]
                        except Exception:
                            line_width = len(test_line) * font_size * 0.6
                        
                        if line_width <= max_width:
                            current_line = test_line
                        else:
                            if current_line:
                                lines.append(current_line)
                            current_line = char
                    if current_line:
                        lines.append(current_line)
                    return lines if lines else [text]
                
                lines = wrap_text_by_width(sample_text, font, max_line_width)
                line_height = font_size + 4
                total_text_height = len(lines) * line_height
                
                # 计算起始 Y 位置
                if position == "bottom":
                    start_y = h - margin - total_text_height
                elif position == "top":
                    start_y = margin
                else:
                    start_y = (h - total_text_height) // 2
                
                # 绘制每行文字
                for i, line in enumerate(lines):
                    try:
                        bbox = draw.textbbox((0, 0), line, font=font)
                        text_width = bbox[2] - bbox[0]
                    except Exception:
                        text_width = len(line) * font_size * 0.6
                    
                    x = (w - text_width) // 2
                    y = start_y + i * line_height
                    
                    # 绘制描边
                    if outline_width > 0:
                        for dx in range(-outline_width, outline_width + 1):
                            for dy in range(-outline_width, outline_width + 1):
                                if dx != 0 or dy != 0:
                                    draw.text((x + dx, y + dy), line, font=font, fill=outline_rgb)
                    
                    # 绘制文字
                    draw.text((x, y), line, font=font, fill=font_rgb)
                    if is_bold:
                        draw.text((x + 1, y), line, font=font, fill=font_rgb)
                
                # 转回 OpenCV 并缩放
                frame = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
                
                # 缩放到动态计算的预览尺寸（使用更高质量的插值算法）
                scale = min(preview_img_width / w, preview_img_height / h)
                new_w, new_h = int(w * scale), int(h * scale)
                frame = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_LANCZOS4)
                
                # 转为 base64（更高质量）
                _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
                img_base64 = base64.b64encode(buffer).decode('utf-8')
                
                preview_image.src = img_base64
                self._page.update()
                
            except Exception as ex:
                logger.error(f"渲染预览失败: {ex}")
        
        def on_slider_change(e):
            """进度条变化时更新预览。"""
            seek_time = e.control.value
            current_time[0] = seek_time
            
            # 更新时间显示
            time_text.value = f"{int(seek_time // 60):02d}:{int(seek_time % 60):02d} / {int(duration // 60):02d}:{int(duration % 60):02d}"
            
            # 读取对应帧
            cap = cv2.VideoCapture(str(file_path))
            try:
                if cap.isOpened():
                    frame_num = int(seek_time * fps)
                    cap.set(cv2.CAP_PROP_POS_FRAMES, frame_num)
                    ret, frame = cap.read()
                else:
                    ret, frame = False, None
            finally:
                cap.release()
            
            if ret and frame is not None:
                current_frame[0] = frame
                render_preview()
        
        def on_setting_change(e):
            """设置变化时更新预览。"""
            render_preview()
        
        time_slider.on_change = on_slider_change
        
        # 当前字体设置
        current_font_key = [settings["font_key"]]
        current_font_display = [settings["font_display"]]
        current_custom_font_path = [settings.get("custom_font_path")]
        
        # 当前颜色设置
        current_font_color = [settings["font_color"]]
        current_outline_color = [settings["outline_color"]]
        
        # 构建字体查找表
        font_lookup = {}
        windows_fonts_dir = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Fonts")
        
        for font_key, display_name in self.system_fonts:
            font_path = None
            if font_key != "System":
                # 尝试多种方式查找字体文件
                possible_names = [font_key]
                # 添加常见的变体名称
                if " " in font_key:
                    possible_names.append(font_key.replace(" ", ""))
                
                for name in possible_names:
                    for ext in [".ttf", ".ttc", ".otf", ".TTF", ".TTC", ".OTF"]:
                        test_path = os.path.join(windows_fonts_dir, name + ext)
                        if os.path.exists(test_path):
                            font_path = test_path
                            break
                    if font_path:
                        break
            
            font_lookup[font_key] = {"display_name": display_name, "path": font_path}
        
        # ASS颜色转换为十六进制RGB
        def ass_to_hex(ass_color: str) -> str:
            """将ASS颜色(&HBBGGRR)转换为#RRGGBB格式。"""
            c = ass_color.replace("&H", "").replace("&h", "")
            if len(c) == 6:
                return f"#{c[4:6]}{c[2:4]}{c[0:2]}"
            return "#FFFFFF"
        
        def hex_to_ass(hex_color: str) -> str:
            """将#RRGGBB转换为ASS颜色(&HBBGGRR)格式。"""
            c = hex_color.replace("#", "")
            if len(c) == 6:
                return f"&H{c[4:6]}{c[2:4]}{c[0:2]}"
            return "&HFFFFFF"
        
        # ===== 字体选择区域（直接嵌入界面） =====
        font_list_column = ft.Column(controls=[], spacing=0, scroll=ft.ScrollMode.AUTO)
        
        # 分页参数
        font_page_size = 30  # 每页显示数量
        font_loaded_count = [0]  # 已加载数量
        font_filter_text = [""]  # 当前搜索文本
        
        def select_font(key, name, path=None):
            """选择字体。"""
            current_font_key[0] = key
            current_font_display[0] = name
            current_custom_font_path[0] = path
            update_font_list(font_filter_text[0], keep_selection=True)
            render_preview()
        
        def get_filtered_fonts(filter_text=""):
            """获取过滤后的字体列表。"""
            if not filter_text:
                return list(self.system_fonts)
            return [(fk, dn) for fk, dn in self.system_fonts 
                    if filter_text.lower() in dn.lower() or filter_text.lower() in fk.lower()]
        
        def update_font_list(filter_text="", keep_selection=False):
            """更新字体列表显示（分页加载）。"""
            font_filter_text[0] = filter_text
            font_list_column.controls.clear()
            
            filtered = get_filtered_fonts(filter_text)
            total_count = len(filtered)
            
            # 搜索时显示更多结果，否则只显示初始数量
            display_count = min(font_page_size, total_count) if not filter_text else min(50, total_count)
            font_loaded_count[0] = display_count
            
            for fk, dn in filtered[:display_count]:
                is_selected = fk == current_font_key[0]
                font_path = font_lookup.get(fk, {}).get("path")
                font_list_column.controls.append(
                    ft.Container(
                        content=ft.Row([
                            ft.Text(dn, size=12, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Icon(ft.Icons.CHECK, size=14, color=ft.Colors.PRIMARY) if is_selected else ft.Container(width=14),
                        ]),
                        padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                        ink=True,
                        on_click=lambda _, key=fk, name=dn, p=font_path: select_font(key, name, p),
                        bgcolor=ft.Colors.PRIMARY_CONTAINER if is_selected else None,
                        border_radius=4,
                    )
                )
            
            # 如果还有更多字体，添加"加载更多"按钮
            if display_count < total_count:
                font_list_column.controls.append(
                    ft.Container(
                        content=ft.Text(
                            f"显示 {display_count}/{total_count} 个，输入搜索查找更多",
                            size=11,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        padding=ft.Padding.symmetric(vertical=8),
                        alignment=ft.Alignment.CENTER,
                    )
                )
            
            self._page.update()
        
        # 字体搜索框
        font_search_field = workspace_text_field(
            hint_text="搜索字体...",
            prefix_icon=ft.Icons.SEARCH,
            height=36,
            content_padding=8,
            border_radius=BORDER_RADIUS_MEDIUM,
            expand=True,
            on_change=lambda e: update_font_list(e.control.value),
        )
        
        # 对话框内的字体文件选择
        async def pick_font_file_async():
            """打开字体文件选择器。"""
            files = await pick_files(
                self._page,
                dialog_title="选择字体文件",
                allowed_extensions=["ttf", "otf", "ttc", "woff", "woff2"],
                allow_multiple=False,
            )
            if files and len(files) > 0:
                font_file_path = files[0].path
                try:
                    font_file = Path(font_file_path)
                    if font_file.exists():
                        font_name = font_file.stem
                        custom_font_key = f"CustomFont_{font_name}"
                        
                        fonts_map = dict(getattr(self._page, "fonts", None) or {})
                        fonts_map[custom_font_key] = str(font_file)
                        self._page.fonts = fonts_map
                        
                        current_font_key[0] = custom_font_key
                        current_font_display[0] = f"{font_name} (外部)"
                        current_custom_font_path[0] = str(font_file)
                        
                        update_font_list()
                        render_preview()
                        
                        logger.info(f"对话框内加载外部字体: {font_file_path}")
                except Exception as ex:
                    logger.error(f"加载字体文件失败: {ex}")
                    self._show_snackbar(f"加载字体失败: {ex}")
        
        # 导入字体按钮
        import_font_btn = ft.Button(
            "导入",
            icon=ft.Icons.UPLOAD_FILE,
            on_click=lambda _: self._page.run_task(pick_font_file_async),
            height=36,
        )
        
        # 字体列表容器
        font_list_container = ft.Container(
            content=font_list_column,
            height=120,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
            padding=4,
        )
        
        # 初始化字体列表
        update_font_list()
        
        # ===== 颜色选择区域（直接嵌入界面） =====
        # 解析当前颜色的 RGB 值
        def parse_hex_to_rgb(hex_color):
            hex_val = hex_color.replace("#", "")
            r = int(hex_val[0:2], 16) if len(hex_val) >= 2 else 255
            g = int(hex_val[2:4], 16) if len(hex_val) >= 4 else 255
            b = int(hex_val[4:6], 16) if len(hex_val) >= 6 else 255
            return r, g, b
        
        # 字体颜色 RGB 值
        fc_hex = ass_to_hex(current_font_color[0])
        fc_r, fc_g, fc_b = parse_hex_to_rgb(fc_hex)
        font_color_rgb = [fc_r, fc_g, fc_b]
        
        # 描边颜色 RGB 值  
        oc_hex = ass_to_hex(current_outline_color[0])
        oc_r, oc_g, oc_b = parse_hex_to_rgb(oc_hex)
        outline_color_rgb = [oc_r, oc_g, oc_b]
        
        # 字体颜色预览块
        font_color_preview = ft.Container(
            width=32, height=32,
            bgcolor=fc_hex,
            border_radius=4,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
        )
        
        # 描边颜色预览块
        outline_color_preview = ft.Container(
            width=32, height=32,
            bgcolor=oc_hex,
            border_radius=4,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
        )
        
        # 字体颜色滑动条
        def update_font_color():
            new_hex = f"#{font_color_rgb[0]:02X}{font_color_rgb[1]:02X}{font_color_rgb[2]:02X}"
            font_color_preview.bgcolor = new_hex
            current_font_color[0] = hex_to_ass(new_hex)
            self._page.update()
            render_preview()
        
        def on_fc_r_change(e):
            font_color_rgb[0] = int(e.control.value)
            update_font_color()
        
        def on_fc_g_change(e):
            font_color_rgb[1] = int(e.control.value)
            update_font_color()
        
        def on_fc_b_change(e):
            font_color_rgb[2] = int(e.control.value)
            update_font_color()
        
        fc_r_slider = ft.Slider(min=0, max=255, value=fc_r, active_color=ft.Colors.RED, on_change=on_fc_r_change, expand=True)
        fc_g_slider = ft.Slider(min=0, max=255, value=fc_g, active_color=ft.Colors.GREEN, on_change=on_fc_g_change, expand=True)
        fc_b_slider = ft.Slider(min=0, max=255, value=fc_b, active_color=ft.Colors.BLUE, on_change=on_fc_b_change, expand=True)
        
        # 描边颜色滑动条
        def update_outline_color():
            new_hex = f"#{outline_color_rgb[0]:02X}{outline_color_rgb[1]:02X}{outline_color_rgb[2]:02X}"
            outline_color_preview.bgcolor = new_hex
            current_outline_color[0] = hex_to_ass(new_hex)
            self._page.update()
            render_preview()
        
        def on_oc_r_change(e):
            outline_color_rgb[0] = int(e.control.value)
            update_outline_color()
        
        def on_oc_g_change(e):
            outline_color_rgb[1] = int(e.control.value)
            update_outline_color()
        
        def on_oc_b_change(e):
            outline_color_rgb[2] = int(e.control.value)
            update_outline_color()
        
        oc_r_slider = ft.Slider(min=0, max=255, value=oc_r, active_color=ft.Colors.RED, on_change=on_oc_r_change, expand=True)
        oc_g_slider = ft.Slider(min=0, max=255, value=oc_g, active_color=ft.Colors.GREEN, on_change=on_oc_g_change, expand=True)
        oc_b_slider = ft.Slider(min=0, max=255, value=oc_b, active_color=ft.Colors.BLUE, on_change=on_oc_b_change, expand=True)
        
        # 预设颜色
        preset_colors = ["#FFFFFF", "#000000", "#FF0000", "#00FF00", "#0000FF", "#FFFF00", "#FF00FF", "#00FFFF"]
        
        def apply_preset_to_font(hex_c):
            r, g, b = parse_hex_to_rgb(hex_c)
            font_color_rgb[0], font_color_rgb[1], font_color_rgb[2] = r, g, b
            fc_r_slider.value, fc_g_slider.value, fc_b_slider.value = r, g, b
            update_font_color()
        
        def apply_preset_to_outline(hex_c):
            r, g, b = parse_hex_to_rgb(hex_c)
            outline_color_rgb[0], outline_color_rgb[1], outline_color_rgb[2] = r, g, b
            oc_r_slider.value, oc_g_slider.value, oc_b_slider.value = r, g, b
            update_outline_color()
        
        font_preset_row = ft.Row([
            ft.Container(width=16, height=16, bgcolor=c, border_radius=2, border=ft.Border.all(1, ft.Colors.OUTLINE), 
                        ink=True, on_click=lambda _, hc=c: apply_preset_to_font(hc)) for c in preset_colors
        ], spacing=2)
        
        outline_preset_row = ft.Row([
            ft.Container(width=16, height=16, bgcolor=c, border_radius=2, border=ft.Border.all(1, ft.Colors.OUTLINE),
                        ink=True, on_click=lambda _, hc=c: apply_preset_to_outline(hc)) for c in preset_colors
        ], spacing=2)
        
        # 字体颜色区域
        font_color_area = ft.Column([
            ft.Row([
                font_color_preview,
                ft.Column([
                    ft.Row([ft.Text("R", size=10, color=ft.Colors.RED, width=12), fc_r_slider], spacing=2),
                    ft.Row([ft.Text("G", size=10, color=ft.Colors.GREEN, width=12), fc_g_slider], spacing=2),
                    ft.Row([ft.Text("B", size=10, color=ft.Colors.BLUE, width=12), fc_b_slider], spacing=2),
                ], spacing=0, expand=True),
            ], spacing=8),
            font_preset_row,
        ], spacing=4)
        
        # 描边颜色区域
        outline_color_area = ft.Column([
            ft.Row([
                outline_color_preview,
                ft.Column([
                    ft.Row([ft.Text("R", size=10, color=ft.Colors.RED, width=12), oc_r_slider], spacing=2),
                    ft.Row([ft.Text("G", size=10, color=ft.Colors.GREEN, width=12), oc_g_slider], spacing=2),
                    ft.Row([ft.Text("B", size=10, color=ft.Colors.BLUE, width=12), oc_b_slider], spacing=2),
                ], spacing=0, expand=True),
            ], spacing=8),
            outline_preset_row,
        ], spacing=4)
        
        # 创建设置控件（添加 on_change 回调）
        font_size_field = workspace_text_field(
            label="字号",
            value=settings["font_size"],
            width=80,
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=on_setting_change,
        )
        
        font_weight_dropdown = workspace_dropdown(
            label="粗细",
            width=100,
            options=[
                ft.dropdown.Option(key="normal", text="常规"),
                ft.dropdown.Option(key="bold", text="粗体"),
                ft.dropdown.Option(key="light", text="细体"),
            ],
            value=settings["font_weight"],
            on_select=on_setting_change,
        )
        
        outline_width_dropdown = workspace_dropdown(
            label="描边",
            width=100,
            options=[
                ft.dropdown.Option(key="0", text="无描边"),
                ft.dropdown.Option(key="1", text="细 (1px)"),
                ft.dropdown.Option(key="2", text="中 (2px)"),
                ft.dropdown.Option(key="3", text="粗 (3px)"),
                ft.dropdown.Option(key="4", text="超粗 (4px)"),
            ],
            value=settings["outline_width"],
            on_select=on_setting_change,
        )
        
        position_dropdown = workspace_dropdown(
            label="位置",
            width=90,
            options=[
                ft.dropdown.Option(key="bottom", text="底部"),
                ft.dropdown.Option(key="top", text="顶部"),
                ft.dropdown.Option(key="center", text="居中"),
            ],
            value=settings["position"],
            on_select=on_setting_change,
        )
        
        margin_field = workspace_text_field(
            label="边距",
            value=settings["margin"],
            width=70,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix="px",
            on_change=on_setting_change,
        )
        
        max_width_field = workspace_text_field(
            label="最大宽度",
            value=settings["max_width"],
            width=90,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix="%",
            on_change=on_setting_change,
        )
        
        dialog = None

        def cleanup_and_close():
            """清理资源并关闭对话框。"""
            close_dialog(self._page, dialog)
        
        def save_settings(e):
            """保存设置。"""
            saved_settings = {
                "font_key": current_font_key[0],
                "font_display": current_font_display[0],
                "custom_font_path": current_custom_font_path[0],
                "font_size": font_size_field.value,
                "font_weight": font_weight_dropdown.value,
                "font_color": current_font_color[0],
                "outline_width": outline_width_dropdown.value,
                "outline_color": current_outline_color[0],
                "position": position_dropdown.value,
                "margin": margin_field.value,
                "max_width": max_width_field.value,
            }
            self.video_settings[file_key] = saved_settings
            logger.info(f"保存视频字幕设置: {file_path.name} -> 字体: {current_font_display[0]}, 路径: {current_custom_font_path[0]}")
            cleanup_and_close()
            self._update_file_list()
            self._show_snackbar("已保存该视频的字幕设置")
        
        def use_global_settings(e):
            """使用全局设置。"""
            if file_key in self.video_settings:
                del self.video_settings[file_key]
            cleanup_and_close()
            self._update_file_list()
            self._show_snackbar("已恢复使用全局设置")
        
        def close_dialog(e):
            cleanup_and_close()
        
        # 左侧设置面板（直接嵌入字体和颜色选择）
        settings_panel = ft.Column([
            ft.Text(f"📹 {file_path.name}", size=12, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, width=settings_panel_width - 20),
            ft.Container(height=8),
            
            # 字体选择区域
            ft.Text("字体", size=13, weight=ft.FontWeight.W_500),
            ft.Row([font_search_field, import_font_btn], spacing=PADDING_SMALL),
            font_list_container,
            ft.Container(height=12),
            ft.Row([font_size_field, font_weight_dropdown], spacing=PADDING_SMALL),
            ft.Container(height=10),
            
            # 字体颜色
            ft.Text("字体颜色", size=13, weight=ft.FontWeight.W_500),
            font_color_area,
            ft.Container(height=6),
            
            # 描边颜色
            ft.Text("描边颜色", size=13, weight=ft.FontWeight.W_500),
            outline_color_area,
            ft.Container(height=6),
            
            # 描边和位置
            ft.Text("描边和位置", size=13, weight=ft.FontWeight.W_500),
            ft.Row([outline_width_dropdown, position_dropdown, margin_field, max_width_field], spacing=PADDING_SMALL, wrap=True),
        ], spacing=4, width=settings_panel_width, scroll=ft.ScrollMode.AUTO)
        
        # 右侧预览面板
        preview_panel = ft.Column([
            ft.Text("实时预览", size=14, weight=ft.FontWeight.W_500),
            ft.Container(
                content=preview_image,
                bgcolor=ft.Colors.BLACK,
                border_radius=BORDER_RADIUS_MEDIUM,
                padding=4,
                alignment=ft.Alignment.CENTER,
            ),
            ft.Container(height=PADDING_SMALL),
            ft.Row([
                time_text,
                time_slider,
            ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER, expand=True),
        ], spacing=PADDING_SMALL, horizontal_alignment=ft.CrossAxisAlignment.CENTER, expand=True)
        
        # 对话框内容
        dialog = ft.AlertDialog(
            title=ft.Row([
                ft.Icon(ft.Icons.TUNE, size=24),
                ft.Container(width=8),
                ft.Text("字幕样式设置", size=18, weight=ft.FontWeight.W_500),
                ft.Container(expand=True),
                ft.IconButton(ft.Icons.CLOSE, on_click=close_dialog),
            ]),
            content=ft.Container(
                content=ft.Row([
                    settings_panel,
                    ft.VerticalDivider(width=1),
                    preview_panel,
                ], spacing=PADDING_LARGE, expand=True),
                width=dialog_width - 60,
                height=dialog_height - 120,
                padding=PADDING_MEDIUM,
            ),
            actions=[
                ft.TextButton("使用全局设置", on_click=use_global_settings),
                ft.Container(expand=True),
                ft.Button("保存设置", on_click=save_settings),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
            modal=True,
            shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
        )
        
        self._page.show_dialog(dialog)
        
        # 初始渲染预览
        render_preview()
