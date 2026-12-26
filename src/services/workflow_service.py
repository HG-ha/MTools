# -*- coding: utf-8 -*-
"""工具流水线 (Workflow) 可视化编排与批处理服务模块。

允许用户通过全可视化步骤卡片将多个 MTools 文件处理工具串联为批处理工作流预设，
支持一键批量执行、目录监控自动触发及 MCP 调用，彻底告别手写 JSON。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Callable, Optional, TYPE_CHECKING

from utils import get_unique_path

if TYPE_CHECKING:
    from services.config_service import ConfigService


DEFAULT_WORKFLOW_PRESETS: list[dict[str, Any]] = [
    {
        "name": "图片发布优化",
        "description": "去除 EXIF 隐私信息 → 限制最大宽度 1920px → 转为高画质 WebP",
        "builtin": True,
        "steps": [
            {"tool_id": "image.exif", "params": {}},
            {"tool_id": "image.resize", "params": {"width": 1920, "keep_aspect": True}},
            {"tool_id": "image.format", "params": {"target_format": "webp", "quality": "high"}},
        ],
    },
    {
        "name": "高清超分与压缩归档",
        "description": "AI 极速 2 倍超分放大 → 智能均衡压缩减小体积",
        "builtin": True,
        "steps": [
            {"tool_id": "image.enhance", "params": {"model_key": "anime4k_fast", "enhance_scale": 2}},
            {"tool_id": "image.compress", "params": {"quality": "high", "compress_mode_name": "balanced"}},
        ],
    },
    {
        "name": "截图美化加水印",
        "description": "添加圆角阴影渐变背景 → 右下角叠加版权文字水印",
        "builtin": True,
        "steps": [
            {"tool_id": "image.screenshot_beautify", "params": {"gradient": "sunset", "padding": 48, "corner_radius": 14, "window_controls": True}},
            {"tool_id": "image.watermark", "params": {"text": "MTools", "watermark_position": "bottom_right", "font_size": 28}},
        ],
    },
    {
        "name": "PDF 归档打包",
        "description": "文档拍照去阴影矫正 → 多张图片合并为单份 PDF",
        "builtin": True,
        "steps": [
            {"tool_id": "image.doc_scan", "params": {"auto_crop": True, "enhance_mode": "shadow_remove"}},
            {"tool_id": "others.pdf_tool", "params": {"pdf_action": "images_to_pdf"}, "batch_merge": True},
        ],
    },
    {
        "name": "口播视频精简",
        "description": "自动切除静音停顿片段 → 识别生成中文字幕",
        "builtin": True,
        "steps": [
            {"tool_id": "video.silence_remove", "params": {"silence_mode": "ffmpeg", "noise_db": -35.0, "min_silence": 0.6}},
            {"tool_id": "video.subtitle", "params": {"language": "zh"}},
        ],
    },
    {
        "name": "短视频压缩转 GIF",
        "description": "压缩视频至 720p → 导出流畅 GIF 动图",
        "builtin": True,
        "steps": [
            {"tool_id": "video.compress", "params": {"quality": "medium", "scale": "720p"}},
            {"tool_id": "video.to_gif", "params": {"gif_mode": "gif", "fps": 12, "width": 480}},
        ],
    },
    {
        "name": "播客音频降噪标准化",
        "description": "语音降噪滤波 → 响度标准化 (-16 LUFS) → 导出 192kbps MP3",
        "builtin": True,
        "steps": [
            {"tool_id": "audio.effects", "params": {"audio_fx_op": "effects", "denoise": True}},
            {"tool_id": "audio.edit", "params": {"audio_edit_mode": "loudnorm", "target_lufs": -16.0}},
            {"tool_id": "audio.format", "params": {"target_format": "mp3", "bitrate": 192}},
        ],
    },
]


# 不适合放入文件批处理流水线的纯查询/常驻服务/非文件工具
_EXCLUDED_PIPELINE_TOOLS: frozenset[str] = frozenset({
    "others.workflow",
    "others.folder_watcher",
    "video.screen_record",
    "image.info",
    "image.search",
    "image.to_base64",
    "image.qrcode_decode",
    "image.dedup",
    "video.media_info",
    "audio.to_text",
    "others.project_stats",
    "others.disk_analyzer",
    "others.dir_sync",
    "others.file_hash",
    "others.fulltext_search",
    "others.image_to_url",
    "others.file_to_url",
})

_CATEGORY_META: dict[str, tuple[str, int]] = {
    "image": ("图片处理", 1),
    "video": ("视频处理", 2),
    "audio": ("音频处理", 3),
    "others": ("文档与文件", 4),
    "dev": ("编码与文件", 5),
}

# 常用参数的直观中文名称映射
_FRIENDLY_PARAM_LABELS: dict[str, str] = {
    "quality": "输出画质",
    "compress_mode_name": "压缩强度",
    "target_format": "目标格式",
    "width": "目标宽度 (px)",
    "height": "目标高度 (px)",
    "keep_aspect": "保持宽高比",
    "left": "左边界 (px)",
    "top": "上边界 (px)",
    "right": "右边界 (px)",
    "bottom": "下边界 (px)",
    "rotate_mode": "旋转/翻转方式",
    "angle": "旋转角度 (°)",
    "text": "文本 / 水印内容",
    "watermark_text": "视频水印文字",
    "watermark_position": "水印位置",
    "watermark_opacity": "水印不透明度",
    "font_size": "字号大小",
    "color": "颜色 (#RRGGBB)",
    "bg_color": "背景颜色",
    "remove_mode": "去除方式",
    "model_key": "处理模型",
    "enhance_scale": "放大倍数",
    "denoise_strength": "降噪强度 (0-100)",
    "sharpen_strength": "锐化强度 (0-100)",
    "grayscale": "输出灰度图",
    "puzzle_direction": "拼接方向",
    "puzzle_spacing": "间距 (px)",
    "grid_cols": "网格列数",
    "grid_rows": "网格行数",
    "puzzle_rows": "切分行数",
    "puzzle_cols": "切分列数",
    "puzzle_shuffle": "随机打乱分块",
    "color_space": "色彩模式",
    "binary_threshold": "黑白阈值 (0-255)",
    "border_top": "上边框 (px)",
    "border_bottom": "下边框 (px)",
    "border_left": "左边框 (px)",
    "border_right": "右边框 (px)",
    "corner_radius": "圆角半径 (px)",
    "gif_speed": "播放倍速",
    "gif_reverse": "倒序播放",
    "blur_style": "打码样式",
    "blur_strength": "打码强度",
    "auto_crop": "自动裁边矫正",
    "enhance_mode": "扫描增强效果",
    "icon_targets": "导出图标格式",
    "corner_radius_ratio": "圆角比例",
    "padding_ratio": "内边距比例",
    "gradient": "渐变背景主题",
    "padding": "外边距 (px)",
    "shadow_blur": "阴影柔和度",
    "window_controls": "显示窗口圆点栏",
    "aspect_ratio": "画布比例",
    "filter_preset": "滤镜风格",
    "brightness": "亮度倍率",
    "contrast": "对比度倍率",
    "saturation": "饱和度倍率",
    "blur_radius": "模糊半径",
    "vignette": "暗角强度",
    "wm_op": "盲水印动作",
    "strength": "强度参数",
    "long_op": "长图模式",
    "subtitle_ratio": "字幕条高度比例",
    "slice_height": "单段切分高度 (px)",
    "sprite_op": "雪碧图动作",
    "sprite_padding": "图块间距 (px)",
    "bitrate": "音频码率 (kbps)",
    "sample_rate": "采样率",
    "channels": "声道",
    "speed": "倍速",
    "vocal_output": "分离保留轨道",
    "vocal_keep": "视频保留声轨",
    "audio_edit_mode": "音频处理模式",
    "start_time": "起始时间 (秒)",
    "end_time": "结束时间 (秒)",
    "fade_in": "淡入时长 (秒)",
    "fade_out": "淡出时长 (秒)",
    "target_lufs": "目标响度 (LUFS)",
    "gain_db": "音量增益 (dB)",
    "audio_fx_op": "音效模式",
    "denoise": "开启语音降噪",
    "channel_mode": "声道转换",
    "bass_db": "低音增益 (dB)",
    "treble_db": "高音增益 (dB)",
    "split_mode": "音频分段方式",
    "segment_seconds": "单段时长 (秒)",
    "crf": "CRF 画质值 (0=自动)",
    "scale": "输出分辨率",
    "fps": "目标帧率 (fps)",
    "preset": "编码速度预设",
    "vcodec": "视频编码",
    "acodec": "音频编码",
    "multiplier": "插帧倍率",
    "scene_detect": "转场防伪影检测",
    "max_enhance_frames": "最大超分帧数",
    "subtitle_region": "字幕所在位置",
    "language": "语音语种",
    "target_lang": "翻译语种",
    "bilingual": "生成双语字幕",
    "burn_in": "硬字幕烧录进画面",
    "silence_mode": "静音检测引擎",
    "noise_db": "静音阈值 (dB)",
    "min_silence": "最短静音 (秒)",
    "video_edit_mode": "视频剪辑模式",
    "lossless": "无损快速流拷贝",
    "gif_mode": "导出形式",
    "duration": "持续秒数",
    "sub_op": "字幕处理模式",
    "offset_seconds": "时间轴偏移 (秒)",
    "crop_box": "裁切区域 (w:h:x:y)",
    "rotate_deg": "旋转角度",
    "flip_h": "水平镜像",
    "flip_v": "垂直翻转",
    "secondary_path": "附加输入文件 (如 BGM/对比图)",
    "bgm_mode": "配乐混音方式",
    "orig_volume": "原声音量倍率",
    "bgm_volume": "配乐音量倍率",
    "loop_bgm": "配乐自动循环",
    "compose_mode": "多画面合成方式",
    "pip_position": "画中画位置",
    "key_color": "抠像幕布颜色",
    "pdf_action": "PDF 操作",
    "page_ranges": "页码范围 (如 1-3,5)",
    "every_n": "每几页拆一份",
    "password": "文件密码",
    "docx_action": "Word 转换操作",
    "find_text": "查找文本",
    "replace_text": "替换为",
    "use_regex": "使用正则表达式",
    "prefix": "文件名前缀",
    "suffix": "文件名后缀",
    "numbering": "追加递增序号",
    "dry_run": "仅预览不落盘",
    "photo_width": "证件照宽度 (px)",
    "photo_height": "证件照高度 (px)",
    "vault_op": "加密/解密动作",
    "archive_op": "压缩包动作",
    "source_encoding": "文件名源编码",
    "target_encoding": "目标文本编码",
    "encoding_action": "编码操作",
}

# 下拉枚举值的直观中文展示映射
_OPTION_VALUE_LABELS: dict[str, dict[str, str]] = {
    "quality": {"high": "高画质 (High)", "medium": "标准均衡 (Medium)", "low": "小体积优先 (Low)"},
    "compress_mode_name": {"fast": "快速压缩", "balanced": "智能均衡", "max": "极限压缩"},
    "rotate_mode": {
        "rotate_90": "顺时针旋转 90°",
        "rotate_180": "旋转 180°",
        "rotate_270": "逆时针旋转 90°",
        "flip_horizontal": "水平左右翻转",
        "flip_vertical": "垂直上下翻转",
        "custom": "自定义角度",
    },
    "watermark_position": {
        "bottom_right": "右下角",
        "bottom_left": "左下角",
        "top_right": "右上角",
        "top_left": "左上角",
        "center": "画面正中",
    },
    "pip_position": {
        "bottom_right": "右下角",
        "bottom_left": "左下角",
        "top_right": "右上角",
        "top_left": "左上角",
    },
    "remove_mode": {"simple": "快速区域涂抹修复", "ai": "AI 智能重绘去水印"},
    "color_space": {
        "grayscale": "黑白灰度",
        "binary": "高对比二值化",
        "sepia": "复古怀旧棕",
        "invert": "底片反色",
        "rgb": "标准 RGB",
        "rgba": "带透明通道 RGBA",
        "cmyk": "印刷 CMYK",
    },
    "filter_preset": {
        "vintage": "复古胶片",
        "bw_dramatic": "高反差黑白",
        "warm": "暖阳色调",
        "cool": "清冷色调",
        "sketch": "铅笔素描",
        "pixel_art": "像素艺术",
        "cyberpunk": "赛博霓虹",
        "none": "无预设（手动调色）",
    },
    "gradient": {
        "sunset": "落日暖橙",
        "ocean": "深海蔚蓝",
        "forest": "森系翠绿",
        "lavender": "柔和紫霞",
        "midnight": "暗夜极简",
    },
    "aspect_ratio": {"auto": "自适应原图", "16:9": "16:9 宽屏", "4:3": "4:3 标准", "1:1": "1:1 方形"},
    "blur_style": {"gaussian": "高斯模糊", "mosaic": "像素马赛克", "solid": "纯色遮挡"},
    "enhance_mode": {
        "shadow_remove": "去阴影漂白（推荐文档）",
        "bw_scan": "黑白复印扫描件",
        "gray_clahe": "灰度对比度增强",
        "original": "仅透视矫正保留原色",
    },
    "puzzle_direction": {"horizontal": "横向并排拼接", "vertical": "纵向长图拼接", "grid": "九宫格/网格拼接"},
    "vocal_output": {"both": "同时导出人声与伴奏", "vocals": "仅保留人声", "instrumental": "仅保留伴奏"},
    "vocal_keep": {"vocals": "仅保留人声", "instrumental": "仅保留伴奏（消人声）"},
    "audio_edit_mode": {"loudnorm": "响度标准化", "trim": "按时间截取", "gain": "音量增益调整", "concat": "多音频首尾拼接"},
    "audio_fx_op": {"effects": "降噪与均衡音效", "waveform": "生成音频波形图"},
    "channel_mode": {"keep": "保持原声道", "mono": "混合为单声道", "left": "仅左声道", "right": "仅右声道", "swap": "左右声道互换"},
    "split_mode": {"fixed": "按固定秒数分段", "silence": "按静音停顿自动切分"},
    "scale": {
        "original": "保持原分辨率",
        "4k": "4K (2160p)",
        "2k": "2K (1440p)",
        "1080p": "1080p 全高清",
        "720p": "720p 高清",
        "480p": "480p 标清",
        "360p": "360p 小体积",
    },
    "silence_mode": {"ffmpeg": "FFmpeg 分贝快速切除", "vad": "AI 语音端点检测 (VAD)"},
    "video_edit_mode": {"trim": "截取片段", "merge": "多视频合并为一段"},
    "gif_mode": {"gif": "GIF 动图", "webp": "高清动态 WebP", "thumbnail_grid": "视频九宫格预览墙", "frames": "逐帧序列图"},
    "sub_op": {"shift": "字幕时间轴平移", "clean": "清洗格式标签", "bilingual": "合并双语字幕"},
    "bgm_mode": {"mix": "保留原声叠加背景音乐", "replace": "替换为新背景音轨"},
    "compose_mode": {"hstack": "左右分屏对比", "vstack": "上下分屏对比", "pip": "画中画叠加", "chromakey": "绿幕抠像合成"},
    "subtitle_region": {"bottom": "画面底部字幕区", "top": "画面顶部区域"},
    "pdf_action": {
        "images_to_pdf": "多张图片合并为 PDF",
        "merge": "多份 PDF 合并为一份",
        "split": "按页拆分 PDF",
        "delete": "删除指定页码",
        "rotate": "旋转页面方向",
        "watermark": "添加 PDF 文字水印",
        "encrypt": "PDF 密码加密",
        "decrypt": "PDF 解除密码",
        "extract_images": "提取 PDF 内嵌图片",
        "extract_text": "提取 PDF 纯文本",
    },
    "docx_action": {
        "to_markdown": "转换为 Markdown (.md)",
        "to_html": "转换为网页 (.html)",
        "to_text": "提取纯文本 (.txt)",
        "strip_metadata": "清除作者与修订隐私元数据",
        "extract_images": "提取文档内嵌图片",
    },
    "vault_op": {"encrypt": "AES-256 加密文件", "decrypt": "解密还原文件"},
    "archive_op": {"pack": "打包为 ZIP 压缩包", "extract": "解压压缩包", "fix_zip": "修复中文文件名乱码 ZIP"},
    "encoding_action": {"convert": "转换文件文本编码", "detect": "仅检测编码"},
    "wm_op": {"embed": "嵌入隐形盲水印", "extract": "提取盲水印"},
    "long_op": {"stitch": "多张截图拼接台词长图", "slice": "长图等高切分为多张"},
    "sprite_op": {"pack": "多图打包为雪碧图", "unpack": "透明图集自动切分"},
}


def _context_select_options(tool_id: str, param_name: str) -> Optional[list[tuple[str, str]]]:
    """为非 Literal 字符串参数按所属工具提供高可用下拉可选项。"""
    cat = tool_id.split(".", 1)[0]
    if param_name == "target_format":
        if cat == "image" or tool_id == "image.subtitle_long":
            return [("webp", "WebP (高压缩高画质)"), ("jpg", "JPG / JPEG"), ("png", "PNG (无损透明)"), ("avif", "AVIF"), ("bmp", "BMP"), ("ico", "ICO 图标")]
        if tool_id == "video.extract_audio" or cat == "audio":
            return [("mp3", "MP3 (通用兼容)"), ("wav", "WAV (无损 PCM)"), ("flac", "FLAC (无损压缩)"), ("m4a", "M4A / AAC"), ("ogg", "OGG")]
        if cat == "video":
            return [("mp4", "MP4 (通用 H.264)"), ("mkv", "MKV"), ("mov", "MOV"), ("webm", "WebM")]
        if tool_id == "video.subtitle_tool":
            return [("srt", "SRT 字幕"), ("vtt", "WebVTT 字幕"), ("txt", "纯文本台词")]
    if param_name == "model_key":
        if tool_id in ("image.enhance", "video.enhance"):
            return [
                ("anime4k_fast", "极速超分 (免下载实时运行)"),
                ("realesr-general-x4v3", "RealESRGAN 通用超分"),
                ("RealESRGAN_x4plus", "RealESRGAN 高清写真 4x"),
            ]
        if tool_id == "video.interpolation":
            return [("rife49_fast", "RIFE 4.9 极速版 (FP16)"), ("rife49", "RIFE 4.9 标准版")]
    if param_name == "enhance_scale":
        return [("2", "2 倍放大"), ("4", "4 倍放大")]
    if param_name == "multiplier":
        return [("2.0", "2 倍帧率 (如 30→60fps)"), ("2.5", "2.5 倍帧率 (如 24→60fps)"), ("3.0", "3 倍帧率"), ("4.0", "4 倍帧率")]
    if param_name == "bitrate":
        return [("96", "96 kbps (紧凑语音)"), ("128", "128 kbps (标准)"), ("192", "192 kbps (高音质)"), ("256", "256 kbps"), ("320", "320 kbps (极高音质)")]
    if param_name == "sample_rate":
        return [("original", "保持原采样率"), ("16000", "16000 Hz (语音)"), ("24000", "24000 Hz"), ("44100", "44100 Hz (CD级)"), ("48000", "48000 Hz (影视级)")]
    if param_name == "channels":
        return [("original", "保持原声道"), ("2", "立体声 (2声道)"), ("1", "单声道 (1声道)")]
    if param_name == "language":
        return [("zh", "中文"), ("en", "英文"), ("ja", "日文"), ("yue", "粤语"), ("ko", "韩文")]
    if param_name == "target_lang":
        return [("", "不翻译（仅原语种字幕）"), ("zh-Hans", "简体中文"), ("en", "英文"), ("ja", "日文"), ("ko", "韩文")]
    if param_name == "rotate_deg":
        return [("90", "顺时针 90°"), ("180", "180°"), ("270", "逆时针 90°"), ("0", "不旋转")]
    if param_name == "vcodec":
        return [("libx264", "H.264 (最佳兼容)"), ("libx265", "H.265 / HEVC (更小体积)"), ("copy", "直接流拷贝 (不重编码)")]
    if param_name == "acodec":
        return [("aac", "AAC 音频"), ("mp3", "MP3 音频"), ("copy", "直接流拷贝 (不重编码)")]
    if param_name in _OPTION_VALUE_LABELS:
        return list(_OPTION_VALUE_LABELS[param_name].items())
    return None


def _parse_literal_values(py_type_str: str) -> Optional[list[str]]:
    m = re.match(r"^Literal\[(.*)\]$", py_type_str.strip())
    if not m:
        return None
    try:
        vals = ast.literal_eval(f"[{m.group(1)}]")
        return [str(v) for v in vals]
    except Exception:
        return None


def _eval_default_repr(default_repr: str) -> Any:
    try:
        return ast.literal_eval(default_repr)
    except Exception:
        return default_repr.strip("\"'")


def get_pipeline_tool_catalog() -> list[dict[str, Any]]:
    """返回所有可用于可视化文件批处理流水线的工具目录（含分类、中文名、简介与默认参数）。"""
    from mcp_server.action_guides import TOOL_GUIDES
    from mcp_server.tool_ids import TOOL_ID_MAP
    from utils.tool_metadata import get_tool

    catalog: list[dict[str, Any]] = []
    for tool_id in TOOL_ID_MAP:
        if tool_id in _EXCLUDED_PIPELINE_TOOLS:
            continue
        cat_prefix = tool_id.split(".", 1)[0]
        if cat_prefix not in _CATEGORY_META:
            continue
        guide = TOOL_GUIDES.get(tool_id)
        if not guide:
            continue
        req = list(guide.get("required_params") or [])
        opt = list(guide.get("optional_params") or [])
        all_p = req + opt
        # 仅纳入接受输入文件（单文件或多文件合并）的处理型工具
        if "input_path" not in all_p and "input_paths" not in all_p:
            continue
        # 仅做只读查看或必须提供大量非文件上下文的 dev 工具过滤掉
        if cat_prefix == "dev" and tool_id not in ("dev.encoding",):
            continue

        reg_meta = get_tool(tool_id)
        summary = str(guide.get("summary") or (reg_meta.name if reg_meta else tool_id))
        # 提取简洁主标题
        short_name = reg_meta.name if (reg_meta and reg_meta.name) else summary.split("（", 1)[0]
        cat_label, cat_rank = _CATEGORY_META[cat_prefix]
        form_specs = get_tool_param_form_specs(tool_id)
        default_params: dict[str, Any] = {}
        ex = dict(guide.get("example") or {})
        for fs in form_specs:
            pname = fs["name"]
            if pname in ex and pname not in ("input_path", "input_paths", "output_path", "secondary_path"):
                default_params[pname] = ex[pname]
            elif fs["required"]:
                default_params[pname] = fs["default"]

        # 特殊工具安全默认值覆盖（如批量重命名在流水线中实际执行而非 dry_run）
        if tool_id == "others.batch_rename":
            default_params["dry_run"] = False
        elif tool_id == "others.pdf_tool" and "pdf_action" not in default_params:
            default_params["pdf_action"] = "images_to_pdf"
        elif tool_id == "dev.encoding":
            default_params["encoding_action"] = "convert"
            default_params.setdefault("target_encoding", "utf-8")

        supports_merge = (
            ("input_paths" in req and "input_path" not in req)
            or tool_id in ("image.puzzle.merge", "video.ts_merge", "others.pdf_tool", "video.trim_merge", "audio.edit")
        )
        catalog.append({
            "tool_id": tool_id,
            "name": short_name,
            "summary": summary,
            "category_key": cat_prefix,
            "category_label": cat_label,
            "category_rank": cat_rank,
            "notes": str(guide.get("notes") or ""),
            "supports_merge": supports_merge,
            "default_params": default_params,
            "param_specs": form_specs,
        })

    catalog.sort(key=lambda x: (x["category_rank"], x["tool_id"]))
    return catalog


def get_tool_param_form_specs(tool_id: str) -> list[dict[str, Any]]:
    """为指定 tool_id 生成可视化表单控件描述（完全隐藏 input_path / output_path 等自动串联字段）。"""
    from mcp_server.action_guides import TOOL_GUIDES
    from mcp_server.schema_types import PARAM_SPECS

    guide = TOOL_GUIDES.get(tool_id) or {}
    req = list(guide.get("required_params") or [])
    opt = list(guide.get("optional_params") or [])
    ex = dict(guide.get("example") or {})
    auto_wired = {"input_path", "input_paths", "output_path", "workflow_preset", "workflow_steps_json"}

    specs: list[dict[str, Any]] = []
    for idx, pname in enumerate(req + opt):
        if pname in auto_wired or pname not in PARAM_SPECS:
            continue
        # 过滤掉纯只读探测选项（如 pdf_action="info"）
        py_type_str, json_type, default_repr, raw_desc = PARAM_SPECS[pname]
        default_val = ex.get(pname, _eval_default_repr(default_repr))
        label = _FRIENDLY_PARAM_LABELS.get(pname) or raw_desc.split("：", 1)[0].split("，", 1)[0][:18]
        is_req = pname in req

        ctx_opts = _context_select_options(tool_id, pname)
        lit_vals = _parse_literal_values(py_type_str)

        if py_type_str == "bool":
            ctrl_kind = "switch"
            options: list[tuple[str, str]] = []
            default_val = bool(default_val)
        elif pname == "secondary_path":
            ctrl_kind = "file"
            options = []
            default_val = ""
        elif ctx_opts is not None:
            ctrl_kind = "select"
            options = ctx_opts
            if str(default_val) not in {k for k, _ in options} and options:
                default_val = options[0][0]
        elif lit_vals is not None:
            ctrl_kind = "select"
            lbl_map = _OPTION_VALUE_LABELS.get(pname, {})
            filtered_vals = [v for v in lit_vals if not (pname in ("pdf_action", "docx_action", "archive_op") and v in ("info", "list"))]
            use_vals = filtered_vals or lit_vals
            options = [(v, lbl_map.get(v, v)) for v in use_vals]
            if str(default_val) not in {k for k, _ in options} and options:
                default_val = options[0][0]
        elif json_type == "integer":
            ctrl_kind = "int"
            options = []
        elif json_type == "number":
            ctrl_kind = "float"
            options = []
        else:
            ctrl_kind = "text"
            options = []

        # 前 4 项或必填项或示例包含项默认直接展示，其余归入可折叠“更多参数”保持卡片清爽
        is_primary = is_req or (pname in ex) or (len(specs) < 3)
        specs.append({
            "name": pname,
            "label": label,
            "control": ctrl_kind,
            "json_type": json_type,
            "default": default_val,
            "options": options,
            "required": is_req,
            "primary": is_primary,
            "description": raw_desc,
        })
    return specs


def coerce_step_param_value(spec: dict[str, Any], raw_val: Any) -> Any:
    """将表单控件输入值安全转换为底层工具期望的 Python 类型。"""
    ctrl = spec.get("control")
    jtype = spec.get("json_type")
    if ctrl == "switch":
        return bool(raw_val)
    if jtype == "integer":
        s = str(raw_val if raw_val is not None else "").strip()
        if not s:
            return int(spec.get("default") or 0)
        return int(float(s))
    if jtype == "number":
        s = str(raw_val if raw_val is not None else "").strip()
        if not s:
            return float(spec.get("default") or 0.0)
        v = float(s)
        return int(v) if v.is_integer() and isinstance(spec.get("default"), int) else v
    return str(raw_val if raw_val is not None else "")


def describe_workflow_step(step: dict[str, Any]) -> str:
    """将单个步骤结构格式化为普通用户一眼能读懂的中文摘要。"""
    from mcp_server.action_guides import TOOL_GUIDES
    from utils.tool_metadata import get_tool

    tid = str(step.get("tool_id") or "").strip()
    reg = get_tool(tid)
    guide = TOOL_GUIDES.get(tid) or {}
    tname = reg.name if (reg and reg.name) else str(guide.get("summary") or tid).split("（", 1)[0]
    params = dict(step.get("params") or {})
    if not params:
        return tname

    parts: list[str] = []
    specs_by_name = {s["name"]: s for s in get_tool_param_form_specs(tid)}
    for k, v in params.items():
        if v is None or v == "" or k in ("input_path", "input_paths", "output_path"):
            continue
        sp = specs_by_name.get(k)
        lbl = sp["label"].split(" (", 1)[0] if sp else _FRIENDLY_PARAM_LABELS.get(k, k)
        if isinstance(v, bool):
            if v:
                parts.append(lbl)
            continue
        opt_map = dict(sp["options"]) if (sp and sp.get("options")) else _OPTION_VALUE_LABELS.get(k, {})
        val_str = opt_map.get(str(v), str(v)).split(" (", 1)[0]
        if k in ("width", "height") and str(v) != "0":
            parts.append(f"{lbl}{v}px")
        elif k in ("target_format", "scale", "pdf_action", "docx_action", "enhance_mode", "rotate_mode"):
            parts.append(val_str.upper() if k == "target_format" else val_str)
        else:
            parts.append(f"{lbl}: {val_str}")
        if len(parts) >= 3:
            break

    return f"{tname}（{' · '.join(parts)}）" if parts else tname


def describe_workflow_steps(steps: list[dict[str, Any]]) -> str:
    """将整条流水线步骤列表格式化为『1. xxx → 2. yyy』的可读流程链。"""
    if not steps:
        return "尚未添加处理步骤"
    return " → ".join(f"{i + 1}. {describe_workflow_step(st)}" for i, st in enumerate(steps))


def _infer_final_extension(tool_id: str, params: dict[str, Any], src_suffix: str) -> str:
    tf = str(params.get("target_format") or "").strip().lstrip(".").lower()
    if tf:
        return f".{tf}"
    if tool_id == "others.pdf_tool" and params.get("pdf_action") in ("images_to_pdf", "merge", "watermark", "rotate", "delete", "encrypt", "decrypt"):
        return ".pdf"
    if tool_id == "others.docx_tool":
        act = str(params.get("docx_action") or "to_markdown")
        return {"to_markdown": ".md", "to_html": ".html", "to_text": ".txt"}.get(act, src_suffix)
    if tool_id == "video.to_gif":
        gm = str(params.get("gif_mode") or "gif")
        return {"gif": ".gif", "webp": ".webp", "thumbnail_grid": ".jpg"}.get(gm, src_suffix)
    if tool_id == "video.extract_audio":
        return ".mp3"
    if tool_id == "video.contact_sheet":
        return ".jpg"
    if tool_id == "audio.effects" and params.get("audio_fx_op") == "waveform":
        return ".png"
    return src_suffix


class WorkflowService:
    """批处理工具流水线服务。"""

    CONFIG_KEY = "workflow_presets"

    def __init__(self, config_service: "ConfigService") -> None:
        self.config_service = config_service

    def list_presets(self) -> list[dict[str, Any]]:
        custom = self.config_service.get_config_value(self.CONFIG_KEY, []) or []
        custom_names = {str(p.get("name") or "") for p in custom if isinstance(p, dict)}
        builtins = [p for p in DEFAULT_WORKFLOW_PRESETS if p["name"] not in custom_names]
        return [*builtins, *custom]

    def save_preset(
        self,
        name: str,
        description: str,
        steps: list[dict[str, Any]],
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("预设名称不能为空")
        if not steps:
            raise ValueError("流水线至少需要 1 个步骤")

        auto_desc = (description or "").strip() or describe_workflow_steps(steps)
        custom = list(self.config_service.get_config_value(self.CONFIG_KEY, []) or [])
        custom = [p for p in custom if p.get("name") != clean_name]
        entry = {
            "name": clean_name,
            "description": auto_desc,
            "builtin": False,
            "steps": steps,
        }
        custom.append(entry)
        self.config_service.set_config_value(self.CONFIG_KEY, custom)
        self.config_service.save_config()
        return entry

    def delete_preset(self, name: str) -> bool:
        custom = list(self.config_service.get_config_value(self.CONFIG_KEY, []) or [])
        updated = [p for p in custom if p.get("name") != name]
        if len(updated) == len(custom):
            return False
        self.config_service.set_config_value(self.CONFIG_KEY, updated)
        self.config_service.save_config()
        return True

    def run_pipeline(
        self,
        input_paths: list[Path],
        steps: list[dict[str, Any]],
        output_dir: Optional[Path] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        """兼容目录监控服务的调用签名别名。"""
        res = self.run_workflow(steps, input_paths, output_dir=output_dir, progress_callback=progress_callback)
        res.setdefault("outputs", res.get("output_files", []))
        return res

    def run_workflow(
        self,
        steps: list[dict[str, Any]],
        input_paths: list[Path],
        *,
        output_dir: Optional[Path] = None,
        same_as_source: bool = False,
        progress_callback: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        """按顺序执行多步工具流水线，中间产物自动进临时中转目录并在完成后清理，最终产物落盘至目标目录或各源文件原目录。"""
        if not steps:
            raise ValueError("请至少添加 1 个处理步骤")
        if not input_paths:
            raise ValueError("请至少选择 1 个输入文件")

        import mcp_server.app  # noqa: F401 - 确保所有 handler 已注册
        from mcp_server.handlers import call_handler
        from mcp_server.runtime import init_runtime
        from mcp_server.tool_ids import TOOL_ID_MAP

        init_runtime(self.config_service)

        out_root = Path(output_dir) if output_dir else (self.config_service.get_output_dir() / "workflow")
        if not same_as_source:
            out_root.mkdir(parents=True, exist_ok=True)
        temp_parent = self.config_service.get_temp_dir() if hasattr(self.config_service, "get_temp_dir") else out_root
        temp_parent.mkdir(parents=True, exist_ok=True)
        staging_dir = Path(tempfile.mkdtemp(prefix="wf_stage_", dir=str(temp_parent)))

        current_files = [Path(p) for p in input_paths]
        orig_stems: dict[Path, str] = {Path(p): Path(p).stem for p in input_paths}
        orig_parents: dict[Path, Path] = {Path(p): Path(p).resolve().parent for p in input_paths}
        logs: list[dict[str, Any]] = []
        total_steps = len(steps)

        try:
            for step_idx, step in enumerate(steps):
                tool_id = str(step.get("tool_id", "")).strip()
                if tool_id not in TOOL_ID_MAP:
                    raise ValueError(f"第 {step_idx + 1} 步使用了未知工具: {tool_id}")
                mcp_tool, action = TOOL_ID_MAP[tool_id]
                base_params = dict(step.get("params") or {})
                if tool_id == "dev.encoding":
                    if base_params.pop("encoding_action", "convert") == "convert":
                        action = "encoding_convert"
                step_title = describe_workflow_step(step)
                is_last = step_idx == total_steps - 1
                target_dir = out_root if is_last else staging_dir

                batch_merge = bool(step.get("batch_merge")) or (
                    tool_id in ("image.puzzle.merge", "video.ts_merge")
                    or (tool_id == "video.trim_merge" and base_params.get("video_edit_mode") == "merge")
                    or (tool_id == "audio.edit" and base_params.get("audio_edit_mode") == "concat")
                    or (tool_id == "others.pdf_tool" and base_params.get("pdf_action") in ("merge", "images_to_pdf"))
                )

                if progress_callback:
                    progress_callback(step_idx / total_steps, f"正在执行步骤 {step_idx + 1}/{total_steps}：{step_title}")

                next_files: list[Path] = []
                if batch_merge:
                    if any("," in str(p) for p in current_files):
                        raise ValueError("批量合并路径包含逗号 ','，当前 MCP 参数协议使用逗号分隔路径，请先重命名移除文件名中的逗号")
                    call_params = dict(base_params)
                    call_params["input_paths"] = ",".join(str(p) for p in current_files)
                    first = current_files[0]
                    base_stem = orig_stems.get(first, first.stem)
                    base_parent = orig_parents.get(first, out_root)
                    eff_dir = (base_parent if same_as_source else out_root) if is_last else staging_dir
                    eff_dir.mkdir(parents=True, exist_ok=True)
                    ext = _infer_final_extension(tool_id, call_params, first.suffix)
                    if "output_path" not in call_params:
                        suffix_tag = "_merged" if is_last else f"_s{step_idx + 1}"
                        call_params["output_path"] = str(
                            get_unique_path(eff_dir / f"{base_stem}{suffix_tag}{ext}", add_sequence=True)
                        )
                    resp_str = call_handler(mcp_tool, action=action, **call_params)
                    resp = json.loads(resp_str)
                    logs.append({"step": step_idx + 1, "tool_id": tool_id, "summary": step_title, "result": resp})
                    if not resp.get("ok"):
                        raise RuntimeError(f"步骤 {step_idx + 1}「{step_title}」执行失败: {resp.get('error')}")
                    if resp.get("output_path"):
                        out_p = Path(resp["output_path"])
                        orig_stems[out_p] = base_stem
                        orig_parents[out_p] = base_parent
                        next_files.append(out_p)
                    elif resp.get("output_paths"):
                        for raw_op in resp["output_paths"]:
                            out_p = Path(raw_op)
                            orig_stems[out_p] = base_stem
                            orig_parents[out_p] = base_parent
                            next_files.append(out_p)
                else:
                    for file_idx, fpath in enumerate(current_files):
                        if progress_callback and len(current_files) > 1:
                            sub_pct = (step_idx + (file_idx / len(current_files))) / total_steps
                            progress_callback(sub_pct, f"步骤 {step_idx + 1}/{total_steps}：{step_title} ({fpath.name})")
                        call_params = dict(base_params)
                        call_params["input_path"] = str(fpath)
                        base_stem = orig_stems.get(fpath, fpath.stem)
                        base_parent = orig_parents.get(fpath, out_root)
                        eff_dir = (base_parent if same_as_source else out_root) if is_last else staging_dir
                        eff_dir.mkdir(parents=True, exist_ok=True)
                        ext = _infer_final_extension(tool_id, call_params, fpath.suffix)
                        if "output_path" not in call_params:
                            suffix_tag = "_out" if is_last else f"_s{step_idx + 1}"
                            call_params["output_path"] = str(
                                get_unique_path(eff_dir / f"{base_stem}{suffix_tag}{ext}", add_sequence=True)
                            )
                        resp_str = call_handler(mcp_tool, action=action, **call_params)
                        resp = json.loads(resp_str)
                        logs.append({"step": step_idx + 1, "tool_id": tool_id, "summary": step_title, "input": str(fpath), "result": resp})
                        if not resp.get("ok"):
                            raise RuntimeError(f"步骤 {step_idx + 1}「{step_title}」处理 {fpath.name} 失败: {resp.get('error')}")
                        if resp.get("output_path"):
                            out_p = Path(resp["output_path"])
                            orig_stems[out_p] = base_stem
                            orig_parents[out_p] = base_parent
                            next_files.append(out_p)
                        elif resp.get("output_paths"):
                            for raw_op in resp["output_paths"]:
                                out_p = Path(raw_op)
                                orig_stems[out_p] = base_stem
                                orig_parents[out_p] = base_parent
                                next_files.append(out_p)
                        else:
                            next_files.append(fpath)

                current_files = next_files or current_files

            # 确保所有最终产物均位于目标目录（若最后一步为原地修改在 staging_dir 中，则迁移到目标目录）
            final_outputs: list[Path] = []
            for fp in current_files:
                try:
                    if fp.is_file() and fp.resolve().is_relative_to(staging_dir.resolve()):
                        base_stem = orig_stems.get(fp, fp.stem)
                        dest_dir = orig_parents.get(fp, out_root) if same_as_source else out_root
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        dst = get_unique_path(dest_dir / f"{base_stem}_out{fp.suffix}", add_sequence=True)
                        shutil.copy2(fp, dst)
                        final_outputs.append(dst)
                    else:
                        final_outputs.append(fp)
                except Exception:
                    final_outputs.append(fp)
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

        if progress_callback:
            progress_callback(1.0, f"流水线执行完成，共输出 {len(final_outputs)} 个文件")

        return {
            "output_files": [str(p) for p in final_outputs],
            "steps_executed": total_steps,
            "logs": logs,
        }
