# -*- coding: utf-8 -*-
"""工具注册中心。

集中注册所有可搜索的工具。
"""

from utils import register_tool_manual as _register_tool_manual


def register_all_tools(register_tool_manual=_register_tool_manual):
    """注册所有工具到搜索系统。
    
    默认注册到桌面搜索。无窗口的内部 Agent 可以传入自己的元数据收集器。
    """
    
    # ==================== 图片处理工具 ====================
    
    register_tool_manual(
        name="图片压缩",
        description="专业压缩工具，最高减小80%体积",
        category="图片处理",
        keywords=[
            "压缩", "缩小", "优化", "减小", "瘦身", "图片", "照片", "图像",
            "image", "compress", "optimize", "reduce", "shrink", "minify",
            "jpg", "png", "webp", "jpeg", "体积", "大小", "质量", "无损",
            "批量压缩", "tinypng", "图片变小", "文件变小"
        ],
        icon="COMPRESS_ROUNDED",
        tool_id="image.compress",
        gradient_colors=("#667EEA", "#764BA2"),
    )
    
    register_tool_manual(
        name="格式转换",
        description="支持JPG、PNG、WebP等格式互转",
        category="图片处理",
        keywords=[
            "格式", "转换", "图片", "照片", "图像", "转格式",
            "format", "convert", "transform", "change",
            "png", "jpg", "jpeg", "webp", "bmp", "tiff", "gif", "ico", "heic", "heif", "avif",
            "png转jpg", "jpg转png", "webp转jpg", "heic转jpg", "批量转换", "格式互转"
        ],
        icon="TRANSFORM_ROUNDED",
        tool_id="image.format",
        gradient_colors=("#4FACFE", "#00F2FE"),
    )
    
    register_tool_manual(
        name="尺寸调整",
        description="批量调整图片尺寸和分辨率",
        category="图片处理",
        keywords=[
            "调整", "缩放", "尺寸", "大小", "分辨率", "宽度", "高度", "像素",
            "resize", "scale", "dimension", "size", "resolution", "pixel",
            "放大", "缩小", "等比缩放", "比例", "百分比", "宽高", "px",
            "改大小", "改尺寸", "批量调整"
        ],
        icon="PHOTO_SIZE_SELECT_LARGE_ROUNDED",
        tool_id="image.resize",
        gradient_colors=("#F093FB", "#F5576C"),
    )
    
    register_tool_manual(
        name="图片裁剪",
        description="可视化裁剪，实时预览效果",
        category="图片处理",
        keywords=[
            "裁剪", "剪切", "截取", "裁切", "剪裁", "切图",
            "crop", "cut", "trim", "clip", "slice",
            "自由裁剪", "比例裁剪", "选区", "截图", "抠图", "部分"
        ],
        icon="CROP",
        tool_id="image.crop",
        gradient_colors=("#A8EDEA", "#FED6E3"),
    )
    
    register_tool_manual(
        name="旋转/翻转",
        description="支持GIF动图、实时预览、自定义角度、批量处理",
        category="图片处理",
        keywords=[
            "旋转", "翻转", "镜像", "倒置", "颠倒", "转向",
            "rotate", "flip", "mirror", "turn", "reverse",
            "90", "180", "270", "左转", "右转", "上下翻转", "左右翻转",
            "水平翻转", "垂直翻转", "自定义角度", "任意角度", "顺时针", "逆时针"
        ],
        icon="ROTATE_90_DEGREES_CCW",
        tool_id="image.rotate",
        gradient_colors=("#F77062", "#FE5196"),
    )
    
    register_tool_manual(
        name="背景移除",
        description="AI智能抠图，一键去除背景",
        category="图片处理",
        keywords=[
            "抠图", "背景", "去除", "删除", "透明", "AI", "智能", "去背景",
            "background", "remove", "matting", "cutout", "transparent",
            "换背景", "去底", "扣图", "扣人", "扣物", "人物抠图", "商品抠图",
            "一键抠图", "自动抠图", "ps抠图", "photoshop", "rmbg", "rembg"
        ],
        icon="AUTO_FIX_HIGH",
        tool_id="image.background",
        gradient_colors=("#FA709A", "#FEE140"),
    )
    
    register_tool_manual(
        name="添加水印",
        description="支持单个水印和全屏平铺水印，批量处理，实时预览",
        category="图片处理",
        keywords=[
            "水印", "批量", "文字", "logo", "标记", "版权", "签名",
            "watermark", "batch", "text", "overlay", "stamp", "copyright",
            "平铺水印", "全屏水印", "图片水印", "文字水印", "加水印", "打水印",
            "防盗", "保护", "标识"
        ],
        icon="BRANDING_WATERMARK",
        tool_id="image.watermark",
        gradient_colors=("#FF6FD8", "#3813C2"),
    )
    
    register_tool_manual(
        name="去水印",
        description="AI智能去除图片水印，支持自定义区域",
        category="图片处理",
        keywords=[
            "去水印", "移除", "删除", "擦除", "修复", "AI", "智能", "水印",
            "remove", "watermark", "erase", "inpaint", "STTN", "clean",
            "去除水印", "消除水印", "水印去除", "图片去水印", "照片去水印",
            "去logo", "去文字", "去标记", "修复图片"
        ],
        icon="AUTO_FIX_HIGH",
        tool_id="image.watermark_remove",
        gradient_colors=("#11998E", "#38EF7D"),
    )
    
    register_tool_manual(
        name="图片信息",
        description="查看图片详细信息和EXIF数据",
        category="图片处理",
        keywords=[
            "信息", "查看", "EXIF", "元数据", "属性", "详情", "数据",
            "info", "metadata", "properties", "details", "view",
            "分辨率", "尺寸", "大小", "格式", "拍摄时间", "相机", "镜头",
            "GPS", "位置", "经纬度", "色彩空间", "位深度", "DPI"
        ],
        icon="INFO",
        tool_id="image.info",
        gradient_colors=("#FFA8A8", "#FCFF82"),
    )
    
    register_tool_manual(
        name="去除EXIF",
        description="删除图片元数据，保护隐私",
        category="图片处理",
        keywords=[
            "EXIF", "元数据", "隐私", "删除", "清除", "去除", "移除",
            "metadata", "remove", "privacy", "clean", "strip", "clear",
            "GPS", "位置信息", "拍摄信息", "相机信息", "保护隐私",
            "清理信息", "去定位", "去位置"
        ],
        icon="SECURITY",
        tool_id="image.exif",
        gradient_colors=("#C471F5", "#FA71CD"),
    )
    
    register_tool_manual(
        name="二维码生成",
        description="生成二维码，支持自定义样式",
        category="图片处理",
        keywords=[
            "二维码", "QR", "生成", "创建", "制作", "扫码",
            "qrcode", "generate", "create", "make", "scan",
            "链接", "网址", "文本", "URL", "条形码", "扫一扫",
            "微信二维码", "支付宝二维码", "名片", "分享"
        ],
        icon="QR_CODE_2",
        tool_id="image.qrcode",
        gradient_colors=("#20E2D7", "#F9FEA5"),
    )
    
    register_tool_manual(
        name="图片转Base64",
        description="将图片转换为Base64编码，支持Data URI格式",
        category="图片处理",
        keywords=[
            "Base64", "编码", "转换", "图片", "内联",
            "encode", "data uri", "convert", "base 64",
            "图片编码", "嵌入", "HTML", "CSS", "网页", "前端"
        ],
        icon="CODE",
        tool_id="image.to_base64",
        gradient_colors=("#667EEA", "#764BA2"),
    )
    
    register_tool_manual(
        name="GIF/Live Photo 编辑",
        description="调整 GIF / 实况图的速度、循环等参数，支持导出为视频",
        category="图片处理",
        keywords=[
            "GIF", "动图", "动画", "调整", "速度", "帧数", "循环",
            "实况图", "Live Photo", "实况照片", "动态照片",
            "gif", "animate", "frame", "loop", "speed",
            "加速", "减速", "倒放", "导出视频", "mp4", "分解", "拆分"
        ],
        icon="GIF_BOX",
        tool_id="image.gif",
        gradient_colors=("#FF9A9E", "#FAD0C4"),
    )
    
    register_tool_manual(
        name="图像增强",
        description="AI超分辨率，4倍放大清晰化",
        category="图片处理",
        keywords=[
            "增强", "放大", "超分", "高清", "清晰", "AI", "画质",
            "Real-ESRGAN", "upscale", "enhance", "super resolution",
            "超分辨率", "降噪", "锐化", "4倍", "2倍", "无损放大",
            "图片放大", "照片放大", "提升画质", "老照片修复", "模糊变清晰"
        ],
        icon="AUTO_AWESOME",
        tool_id="image.enhance",
        gradient_colors=("#30CFD0", "#330867"),
    )

    register_tool_manual(
        name="深度估计",
        description="Depth Anything，图片、动态图和视频估计深度",
        category="图片处理",
        keywords=[
            "深度", "深度图", "景深", "距离", "Depth Anything", "depth",
            "单目深度", "深度估计", "3D", "视差", "indoor", "outdoor",
            "GIF", "动图", "webp", "APNG",
        ],
        icon="LAYERS",
        tool_id="image.depth",
        gradient_colors=("#5B86E5", "#36D1DC"),
    )

    register_tool_manual(
        name="AI 换脸",
        description="纯本地 ONNX 单图/批量换脸、长视频流式换脸与摄像头实时换脸",
        category="图片处理",
        keywords=[
            "换脸", "AI换脸", "人脸替换", "Deep-Live-Cam", "InSwapper", "GFPGAN",
            "face swap", "deepfake", "实时换脸", "摄像头换脸", "视频换脸", "五官修复",
        ],
        icon="FACE_RETOUCHING_NATURAL",
        tool_id="image.face_swap",
        gradient_colors=("#FF512F", "#DD2476"),
    )
    
    register_tool_manual(
        name="多图拼接",
        description="横向、纵向、网格拼接图片",
        category="图片处理",
        keywords=[
            "拼接", "合并", "拼图", "组合", "长图", "拼合",
            "merge", "concat", "stitch", "collage", "combine", "join",
            "横向拼接", "纵向拼接", "网格拼接", "图片合并", "照片拼接",
            "多图合一", "九宫格", "朋友圈长图"
        ],
        icon="VIEW_MODULE",
        tool_id="image.puzzle.merge",
        gradient_colors=("#4ECDC4", "#44A08D"),
    )
    
    register_tool_manual(
        name="单图切分",
        description="单图切分为九宫格，可设置间距",
        category="图片处理",
        keywords=[
            "切割", "分割", "拼图", "九宫格", "切分", "拆分",
            "split", "slice", "divide", "grid", "cut",
            "图片分割", "切成小图", "3x3", "朋友圈九宫格", "ins九宫格"
        ],
        icon="GRID_ON",
        tool_id="image.puzzle.split",
        gradient_colors=("#FF6B6B", "#FFE66D"),
    )
    
    register_tool_manual(
        name="图片搜索",
        description="以图搜图，搜索相似图片",
        category="图片处理",
        keywords=[
            "搜索", "以图搜图", "识图", "相似图片", "搜图", "查找", "识别",
            "search", "image search", "similar", "reverse image", "find",
            "找图", "找原图", "找高清", "找来源", "图片识别", "图片查找",
            "百度识图", "谷歌识图", "相似", "出处"
        ],
        icon="IMAGE_SEARCH",
        tool_id="image.search",
        gradient_colors=("#FFA726", "#FB8C00"),
    )
    
    register_tool_manual(
        name="OCR 文字识别",
        description="AI识别图片中的文字，支持中英文",
        category="图片处理",
        keywords=[
            "OCR", "文字识别", "识别", "提取", "文本", "字符",
            "text", "recognition", "extract", "paddleocr", "read",
            "图片转文字", "扫描", "识字", "截图识字", "图片取字",
            "拍照识字", "复制文字", "提取文字", "中文识别", "英文识别"
        ],
        icon="TEXT_FIELDS",
        tool_id="image.ocr",
        gradient_colors=("#667EEA", "#764BA2"),
    )
    
    register_tool_manual(
        name="颜色空间转换",
        description="批量转换图片颜色空间，灰度、反色、复古等",
        category="图片处理",
        keywords=[
            "颜色", "色彩", "空间", "转换", "灰度", "黑白", "反色",
            "color", "space", "convert", "grayscale", "invert", "sepia",
            "RGB", "CMYK", "HSV", "LAB", "RGBA", "二值化", "棕褐色",
            "复古", "滤镜", "批量", "颜色转换", "色彩空间", "印刷"
        ],
        icon="COLOR_LENS",
        tool_id="image.color_space",
        gradient_colors=("#00B4DB", "#0083B0"),
    )
    
    register_tool_manual(
        name="图片边框",
        description="添加边框，支持圆角、透明、按百分比设置",
        category="图片处理",
        keywords=[
            "边框", "边缘", "画框", "相框", "外框", "边界",
            "border", "frame", "edge", "margin", "padding",
            "透明", "颜色", "白边", "黑边", "加框", "添加边框",
            "图片边框", "照片边框", "批量加边框", "圆角", "百分比",
            "rounded", "corner", "percent"
        ],
        icon="BORDER_ALL",
        tool_id="image.border",
        gradient_colors=("#8E2DE2", "#4A00E0"),
    )

    register_tool_manual(
        name="人脸打码",
        description="自动检测人脸或指定区域高斯模糊/马赛克/Emoji遮挡",
        category="图片处理",
        keywords=[
            "人脸", "打码", "马赛克", "隐私", "模糊", "遮挡", "emoji",
            "face", "blur", "mosaic", "privacy", "redact", "censor",
        ],
        icon="FACE_RETOUCHING_OFF",
        tool_id="image.face_blur",
        gradient_colors=("#FF512F", "#DD2476"),
    )

    register_tool_manual(
        name="二维码识别",
        description="批量识别解码图片中的二维码内容",
        category="图片处理",
        keywords=[
            "二维码", "识别", "解码", "扫码", "qr", "qrcode", "decode", "scan",
        ],
        icon="QR_CODE_SCANNER",
        tool_id="image.qrcode_decode",
        gradient_colors=("#11998E", "#38EF7D"),
    )

    register_tool_manual(
        name="文档扫描",
        description="透视拉直拍照文档，去阴影与黑白漂白增强",
        category="图片处理",
        keywords=[
            "文档", "扫描", "矫正", "透视", "去阴影", "漂白", "发票", "合同",
            "scan", "document", "perspective", "deskew", "shadow",
        ],
        icon="DOCUMENT_SCANNER",
        tool_id="image.doc_scan",
        gradient_colors=("#2193b0", "#6dd5ed"),
    )

    register_tool_manual(
        name="App 图标",
        description="一键生成 .ico / .icns / 多尺寸 PNG 图标包",
        category="图片处理",
        keywords=[
            "图标", "ico", "icns", "icon", "app icon", "切图", "圆角", "favicon",
        ],
        icon="APPS",
        tool_id="image.app_icon",
        gradient_colors=("#667EEA", "#764BA2"),
    )

    register_tool_manual(
        name="截图美化",
        description="添加渐变背景、圆角阴影与 macOS 窗口框",
        category="图片处理",
        keywords=[
            "截图", "美化", "渐变", "阴影", "圆角", "shots", "screenshot", "beautify", "mockup",
        ],
        icon="AUTO_AWESOME_MOSAIC",
        tool_id="image.screenshot_beautify",
        gradient_colors=("#FF7E5F", "#FEB47B"),
    )

    register_tool_manual(
        name="相似图清理",
        description="dHash 感知哈希查重，发现并清理相似图片",
        category="图片处理",
        keywords=[
            "相似", "重复", "图片", "查重", "清理", "dhash", "dedup", "duplicate", "similar",
        ],
        icon="FIND_REPLACE",
        tool_id="image.dedup",
        gradient_colors=("#3A7BD5", "#00D2FF"),
    )

    register_tool_manual(
        name="图片对比",
        description="计算两图 PSNR/相似度并输出差异高亮或热力图",
        category="图片处理",
        keywords=["图片对比", "diff", "像素差异", "psnr", "heatmap", "找茬", "ui回归"],
        icon="COMPARE",
        tool_id="image.diff",
        gradient_colors=("#FC466B", "#3F5EFB"),
    )

    register_tool_manual(
        name="主色提取",
        description="K-Means 提取图片主色，生成色卡海报与 CSS 变量",
        category="图片处理",
        keywords=["主色调", "色卡", "调色板", "palette", "kmeans", "配色", "css变量"],
        icon="COLOR_LENS",
        tool_id="image.palette",
        gradient_colors=("#FF9A9E", "#FAD0C4"),
    )

    register_tool_manual(
        name="滤镜调色",
        description="复古/素描/像素风/赛博朋克滤镜及亮度对比度微调",
        category="图片处理",
        keywords=["滤镜", "调色", "复古", "素描", "像素风", "pixel art", "filter", "暗角"],
        icon="PHOTO_FILTER",
        tool_id="image.filter",
        gradient_colors=("#A770EF", "#CF8BF3"),
    )

    register_tool_manual(
        name="隐形水印",
        description="DCT 频域嵌入肉眼不可见的版权盲水印并无原图提取",
        category="图片处理",
        keywords=["盲水印", "隐形水印", "版权", "dct", "blind watermark", "溯源"],
        icon="ENHANCED_ENCRYPTION",
        tool_id="image.blind_watermark",
        gradient_colors=("#2C3E50", "#4CA1AF"),
    )

    register_tool_manual(
        name="社媒裁剪",
        description="小红书/公众号/B站预设裁剪、Code128条码与ASCII字符画",
        category="图片处理",
        keywords=["社媒裁剪", "小红书", "公众号封面", "条形码", "barcode", "code128", "ascii", "字符画"],
        icon="ASPECT_RATIO",
        tool_id="image.social_ascii",
        gradient_colors=("#11998E", "#38EF7D"),
    )

    register_tool_manual(
        name="台词长图",
        description="首图全幅+后续仅拼字幕条，支持超长图按高度分页切片",
        category="图片处理",
        keywords=["电影台词", "台词长图", "字幕拼接", "长图切片", "subtitle stitch", "long image slice"],
        icon="THEATERS",
        tool_id="image.subtitle_long",
        gradient_colors=("#F093FB", "#F5576C"),
    )

    register_tool_manual(
        name="CSS 雪碧图",
        description="多图标紧凑合成雪碧图+CSS坐标，透明图集自动拆成独立PNG",
        category="图片处理",
        keywords=["雪碧图", "sprite", "css sprite", "图集拆分", "atlas", "unpack sprite"],
        icon="GRID_VIEW",
        tool_id="image.sprite_sheet",
        gradient_colors=("#4FACFE", "#00F2FE"),
    )

    register_tool_manual(
        name="EXIF 与 GPS",
        description="批量偏移照片拍摄时间/写版权，提取GPS并互转高德/百度坐标",
        category="图片处理",
        keywords=["exif", "拍摄时间", "校准", "gps", "经纬度", "wgs84", "gcj02", "bd09", "火星坐标"],
        icon="LOCATION_ON",
        tool_id="image.exif_gps",
        gradient_colors=("#FF7E5F", "#FEB47B"),
    )

    register_tool_manual(
        name="配色与壁纸",
        description="无障碍配色 AA/AAA 检测与推荐，离线渲染弥散/极光/晶体壁纸",
        category="图片处理",
        keywords=["wcag", "对比度", "无障碍", "配色", "壁纸", "mesh", "lowpoly", "极光", "wallpaper"],
        icon="WALLPAPER",
        tool_id="image.wcag_wallpaper",
        gradient_colors=("#667EEA", "#764BA2"),
    )
    
    # ==================== 媒体处理工具 ====================
    
    register_tool_manual(
        name="音频格式转换",
        description="转换音频格式(MP3/WAV/AAC等)",
        category="媒体处理",
        keywords=[
            "音频", "声音", "音乐", "格式", "转换", "转格式",
            "audio", "sound", "music", "convert", "format", "transform",
            "mp3", "wav", "aac", "flac", "ogg", "m4a", "wma", "ape",
            "音频转换", "格式互转", "无损转换", "有损转换"
        ],
        icon="AUDIO_FILE_ROUNDED",
        tool_id="audio.format",
        gradient_colors=("#a8edea", "#fed6e3"),
    )
    
    register_tool_manual(
        name="音频压缩",
        description="压缩音频文件大小",
        category="媒体处理",
        keywords=[
            "音频", "声音", "音乐", "压缩", "减小", "缩小",
            "compress", "bitrate", "quality", "reduce", "shrink",
            "比特率", "采样率", "音频变小", "文件变小", "mp3压缩"
        ],
        icon="COMPRESS",
        tool_id="audio.compress",
        gradient_colors=("#fbc2eb", "#a6c1ee"),
    )
    
    register_tool_manual(
        name="音频倍速调整",
        description="调整音频播放速度(0.1x-10x)",
        category="媒体处理",
        keywords=[
            "音频", "倍速", "速度", "快进", "慢放", "加速", "减速",
            "audio", "speed", "slow", "fast", "playback", "tempo", "rate",
            "2倍速", "0.5倍速", "变速", "调速", "播放速度"
        ],
        icon="SPEED",
        tool_id="audio.speed",
        gradient_colors=("#f093fb", "#f5576c"),
    )
    
    register_tool_manual(
        name="人声提取",
        description="AI智能分离人声和伴奏",
        category="媒体处理",
        keywords=[
            "人声", "伴奏", "分离", "提取", "AI", "音轨",
            "vocal", "instrumental", "karaoke", "separation", "extract",
            "卡拉OK", "消除人声", "去人声", "去伴奏", "唱歌", "KTV",
            "纯音乐", "纯人声", "背景音乐", "BGM", "伴唱"
        ],
        icon="MUSIC_NOTE",
        tool_id="audio.vocal_extraction",
        gradient_colors=("#ffecd2", "#fcb69f"),
    )
    
    register_tool_manual(
        name="音视频转文字",
        description="AI语音识别，音视频转文字字幕",
        category="媒体处理",
        keywords=[
            "语音识别", "转文字", "字幕", "语音", "文字", "AI",
            "Whisper", "SenseVoice", "speech", "recognition", "subtitle", "srt",
            "转录", "音频", "视频", "转文本", "听写", "录音转文字",
            "视频转文字", "会议记录", "采访转录", "语音转文字"
        ],
        icon="TRANSCRIBE",
        tool_id="audio.to_text",
        gradient_colors=("#a8c0ff", "#3f2b96"),
    )
    
    register_tool_manual(
        name="文字转语音",
        description="AI语音合成，支持本地模型与 Edge TTS 在线语音",
        category="媒体处理",
        keywords=[
            "语音合成", "文字转语音", "TTS", "朗读", "配音", "Edge TTS", "edge", "微软", "在线语音",
            "text to speech", "tts", "speech synthesis", "voice",
            "合成语音", "语音生成", "文本转语音", "AI配音",
            "sherpa", "vits", "kokoro", "piper", "matcha",
        ],
        icon="RECORD_VOICE_OVER",
        tool_id="audio.text_to_speech",
        gradient_colors=("#6a11cb", "#2575fc"),
    )

    register_tool_manual(
        name="音频剪辑",
        description="裁剪淡入淡出、多段拼接与 EBU R128 响度标准化",
        category="媒体处理",
        keywords=[
            "音频", "裁剪", "拼接", "合并", "淡入", "淡出", "音量", "增益", "响度", "loudnorm",
            "audio", "trim", "concat", "gain", "normalize", "lufs",
        ],
        icon="AUDIO_FILE",
        tool_id="audio.edit",
        gradient_colors=("#43cea2", "#185a9d"),
    )

    register_tool_manual(
        name="音频降噪",
        description="FFT 降噪、高低音 EQ、声道拆分与高清波形 PNG 导出",
        category="媒体处理",
        keywords=["音频降噪", "afftdn", "声道", "单声道", "波形图", "waveform", "eq", "audio effects"],
        icon="GRAPHIC_EQ",
        tool_id="audio.effects",
        gradient_colors=("#00C9FF", "#92FE9D"),
    )

    register_tool_manual(
        name="音频切片",
        description="按固定时长、时间点/CUE 表或静音停顿拆分长音频",
        category="媒体处理",
        keywords=["音频分轨", "切片", "cue", "静音拆分", "播客切片", "audio split", "segment"],
        icon="CONTENT_CUT",
        tool_id="audio.split_track",
        gradient_colors=("#667EEA", "#764BA2"),
    )
    
    register_tool_manual(
        name="视频压缩",
        description="减小视频文件大小，支持CRF和分辨率调整",
        category="媒体处理",
        keywords=[
            "视频", "压缩", "减小", "优化", "缩小",
            "video", "compress", "reduce", "optimize", "shrink",
            "crf", "分辨率", "码率", "视频变小", "文件变小",
            "mp4压缩", "视频瘦身", "批量压缩"
        ],
        icon="COMPRESS",
        tool_id="video.compress",
        gradient_colors=("#84fab0", "#8fd3f4"),
    )
    
    register_tool_manual(
        name="视频格式转换",
        description="支持MP4、AVI、MKV等格式互转",
        category="媒体处理",
        keywords=[
            "视频", "格式", "转换", "转格式",
            "video", "convert", "format", "transform",
            "mp4", "avi", "mkv", "mov", "flv", "wmv", "webm", "ts", "m4v",
            "视频转换", "格式互转", "转mp4", "转avi"
        ],
        icon="VIDEO_FILE_ROUNDED",
        tool_id="video.convert",
        gradient_colors=("#a8edea", "#fed6e3"),
    )
    
    register_tool_manual(
        name="视频提取音频",
        description="从视频中提取音频轨道",
        category="媒体处理",
        keywords=[
            "提取", "导出", "分离", "音频", "声音", "视频",
            "extract", "export", "audio", "sound", "mp3", "separate",
            "视频转音频", "转mp3", "取音频", "只要声音", "提取声音"
        ],
        icon="AUDIO_FILE_ROUNDED",
        tool_id="video.extract_audio",
        gradient_colors=("#ff9a9e", "#fad0c4"),
    )
    
    register_tool_manual(
        name="视频倍速调整",
        description="调整视频播放速度(0.1x-10x)",
        category="媒体处理",
        keywords=[
            "倍速", "速度", "快进", "慢放", "加速", "减速", "视频",
            "speed", "slow", "fast", "playback", "time", "rate",
            "2x", "0.5x", "10x", "变速", "调速", "慢动作", "快放"
        ],
        icon="SPEED",
        tool_id="video.speed",
        gradient_colors=("#667eea", "#764ba2"),
    )
    
    register_tool_manual(
        name="视频人声分离",
        description="分离视频中的人声和背景音",
        category="媒体处理",
        keywords=[
            "人声", "伴奏", "背景音", "分离", "视频", "音频",
            "vocal", "instrumental", "separation", "AI", "extract",
            "消音", "卡拉OK", "伴唱", "去人声", "去背景音", "去BGM"
        ],
        icon="GRAPHIC_EQ",
        tool_id="video.vocal_separation",
        gradient_colors=("#fbc2eb", "#a6c1ee"),
    )
    
    register_tool_manual(
        name="视频添加水印",
        description="为视频添加文字或图片水印",
        category="媒体处理",
        keywords=[
            "水印", "视频", "文字", "图片", "添加", "版权",
            "overlay", "logo", "stamp", "watermark", "text",
            "视频水印", "加水印", "打水印", "签名", "标识"
        ],
        icon="BRANDING_WATERMARK",
        tool_id="video.watermark",
        gradient_colors=("#ffecd2", "#fcb69f"),
    )
    
    register_tool_manual(
        name="视频修复",
        description="修复损坏、卡顿、无法播放的视频",
        category="媒体处理",
        keywords=[
            "修复", "损坏", "卡顿", "无法播放", "视频", "恢复",
            "repair", "fix", "corrupted", "broken", "recover",
            "索引", "音画不同步", "视频打不开", "视频损坏", "修复视频"
        ],
        icon="HEALING",
        tool_id="video.repair",
        gradient_colors=("#fa709a", "#fee140"),
    )

    register_tool_manual(
        name="视频增强",
        description="AI视频超分辨率增强，提升画质清晰度",
        category="媒体处理",
        keywords=[
            "视频", "增强", "超分辨率", "清晰度", "AI", "画质",
            "Real-ESRGAN", "upscale", "enhance", "super resolution",
            "视频放大", "视频清晰", "4K", "高清", "修复画质"
        ],
        icon="AUTO_AWESOME",
        tool_id="video.enhance",
        gradient_colors=("#30CFD0", "#330867"),
    )

    register_tool_manual(
        name="深度估计",
        description="Depth Anything，图片、动态图和视频估计深度",
        category="媒体处理",
        keywords=[
            "深度", "深度图", "视频深度", "Depth Anything", "depth",
            "GIF", "动图", "单目深度", "景深",
        ],
        icon="LAYERS",
        tool_id="video.depth",
        gradient_colors=("#5B86E5", "#36D1DC"),
    )

    register_tool_manual(
        name="AI 换脸",
        description="视频流式无损音轨换脸、摄像头低延迟实时换脸与图片换脸",
        category="媒体处理",
        keywords=[
            "视频换脸", "实时换脸", "摄像头换脸", "直播换脸", "AI换脸",
            "Deep-Live-Cam", "InSwapper", "GFPGAN", "face swap", "口型保留",
        ],
        icon="FACE_RETOUCHING_NATURAL",
        tool_id="video.face_swap",
        gradient_colors=("#FF512F", "#DD2476"),
    )
    
    register_tool_manual(
        name="视频插帧",
        description="AI帧率提升，让视频更流畅",
        category="媒体处理",
        keywords=[
            "视频", "插帧", "帧率", "提升", "流畅", "AI",
            "RIFE", "interpolation", "smooth", "frame", "rate", "fps",
            "60帧", "120帧", "补帧", "视频流畅", "丝滑", "慢动作"
        ],
        icon="SLOW_MOTION_VIDEO",
        tool_id="video.interpolation",
        gradient_colors=("#667eea", "#764ba2"),
    )
    
    register_tool_manual(
        name="视频去字幕/水印",
        description="AI智能移除视频字幕和水印",
        category="媒体处理",
        keywords=[
            "视频", "去除", "移除", "字幕", "水印", "AI",
            "subtitle", "watermark", "remove", "erase", "inpaint", "STTN",
            "去字幕", "去水印", "消除", "擦除", "修复", "去logo"
        ],
        icon="AUTO_FIX_HIGH",
        tool_id="video.subtitle_remove",
        gradient_colors=("#FA709A", "#FEE140"),
    )
    
    register_tool_manual(
        name="视频配字幕",
        description="AI语音识别自动生成字幕并烧录到视频",
        category="媒体处理",
        keywords=[
            "视频", "字幕", "配字幕", "语音识别", "AI",
            "subtitle", "caption", "burn", "embed", "speech", "srt", "ass",
            "加字幕", "嵌入字幕", "烧录字幕", "自动字幕", "硬字幕",
            "Whisper", "SenseVoice", "翻译字幕", "双语字幕", "中英字幕"
        ],
        icon="SUBTITLES",
        tool_id="video.subtitle",
        gradient_colors=("#4776E6", "#8E54E9"),
    )
    
    register_tool_manual(
        name="屏幕录制",
        description="使用 FFmpeg 录制屏幕，支持多种格式",
        category="媒体处理",
        keywords=[
            "屏幕", "录制", "录屏", "捕获", "截屏",
            "screen", "record", "capture", "recording", "screencast",
            "屏幕录像", "录制视频", "全屏录制", "区域录制", "桌面录制",
            "FFmpeg", "GDI", "X11", "AVFoundation"
        ],
        icon="VIDEOCAM",
        tool_id="video.screen_record",
        gradient_colors=("#FF416C", "#FF4B2B"),
    )

    register_tool_manual(
        name="静音切除",
        description="自动识别并裁掉口播/播客中的停顿气口与空白片段",
        category="媒体处理",
        keywords=[
            "静音", "切除", "口播", "播客", "粗剪", "vad", "silence", "remove", "trim",
        ],
        icon="CONTENT_CUT",
        tool_id="video.silence_remove",
        gradient_colors=("#F7971E", "#FFD200"),
    )

    register_tool_manual(
        name="视频剪辑",
        description="无损截取视频片段、多段视频拼接合并",
        category="媒体处理",
        keywords=[
            "视频", "裁剪", "截取", "片段", "合并", "拼接", "trim", "merge", "cut", "concat",
        ],
        icon="MOVIE_EDIT",
        tool_id="video.trim_merge",
        gradient_colors=("#56ab2f", "#a8e063"),
    )

    register_tool_manual(
        name="视频转动图",
        description="视频转 GIF / WebP 动图、批量抽帧与缩略图预览墙",
        category="媒体处理",
        keywords=[
            "gif", "webp", "动图", "抽帧", "缩略图", "预览墙", "video to gif", "frames", "thumbnail",
        ],
        icon="GIF",
        tool_id="video.to_gif",
        gradient_colors=("#ee0979", "#ff6a00"),
    )

    register_tool_manual(
        name="媒体信息",
        description="ffprobe 流信息探测与音视频元数据/封面编辑",
        category="媒体处理",
        keywords=[
            "媒体信息", "ffprobe", "编码", "码率", "帧率", "id3", "标签", "封面", "metadata", "probe",
        ],
        icon="INFO_OUTLINE",
        tool_id="video.media_info",
        gradient_colors=("#2193b0", "#6dd5ed"),
    )

    register_tool_manual(
        name="字幕编辑",
        description="字幕平移偏移、双语两条合并与样式标签清理",
        category="媒体处理",
        keywords=["字幕偏移", "时间轴", "双语字幕", "合并字幕", "srt", "vtt", "ass", "subtitle shift"],
        icon="CLOSED_CAPTION",
        tool_id="video.subtitle_tool",
        gradient_colors=("#667EEA", "#764BA2"),
    )

    register_tool_manual(
        name="视频裁切",
        description="自动检测去黑边、自定义裁切、旋转与水平/垂直镜像",
        category="媒体处理",
        keywords=["去黑边", "cropdetect", "视频裁切", "视频旋转", "镜像", "翻转", "video transform"],
        icon="CROP_ROTATE",
        tool_id="video.transform",
        gradient_colors=("#FF512F", "#DD2476"),
    )

    register_tool_manual(
        name="视频配乐",
        description="保留原画质替换音轨或叠加循环背景音乐",
        category="媒体处理",
        keywords=["bgm", "混音", "背景音乐", "换音轨", "配乐", "video audio mix"],
        icon="LIBRARY_MUSIC",
        tool_id="video.bgm_mix",
        gradient_colors=("#F093FB", "#F5576C"),
    )

    register_tool_manual(
        name="视频预览墙",
        description="均匀抽帧拼成带时间戳与文件信息的高清 Contact Sheet",
        category="媒体处理",
        keywords=["预览墙", "contact sheet", "缩略图", "视频抽帧", "封面墙", "video thumbnail grid"],
        icon="GRID_ON",
        tool_id="video.contact_sheet",
        gradient_colors=("#4FACFE", "#00F2FE"),
    )

    register_tool_manual(
        name="视频合成",
        description="左右/上下分屏对比、画中画叠加及绿幕抠像换背景",
        category="媒体处理",
        keywords=["分屏对比", "画中画", "pip", "绿幕抠像", "chromakey", "视频对比", "video compose"],
        icon="MOVIE_FILTER",
        tool_id="video.compose_fx",
        gradient_colors=("#11998E", "#38EF7D"),
    )
    
    # ==================== 开发工具 ====================
    
    register_tool_manual(
        name="Base64转图片",
        description="将Base64编码转换为图片",
        category="开发工具",
        keywords=[
            "Base64", "解码", "图片", "转换", "还原",
            "decode", "image", "data uri", "convert", "base 64",
            "base64转图片", "图片解码", "还原图片"
        ],
        icon="IMAGE_OUTLINED",
        tool_id="dev.base64_to_image",
        gradient_colors=("#4FACFE", "#00F2FE"),
    )
    
    register_tool_manual(
        name="编码转换",
        description="文本编码格式转换",
        category="开发工具",
        keywords=[
            "编码", "转换", "文本", "字符集", "乱码",
            "encoding", "charset", "convert", "text",
            "utf8", "gbk", "gb2312", "unicode", "big5", "iso-8859",
            "乱码修复", "编码转换", "字符编码"
        ],
        icon="TRANSFORM_ROUNDED",
        tool_id="dev.encoding",
        gradient_colors=("#667EEA", "#764BA2"),
    )
    
    register_tool_manual(
        name="JSON 查看器",
        description="格式化并以树形结构查看 JSON",
        category="开发工具",
        keywords=[
            "JSON", "格式化", "查看", "树形", "解析", "美化",
            "prettify", "format", "viewer", "tree", "parse", "beautify",
            "json格式化", "json美化", "json查看", "json编辑", "json校验"
        ],
        icon="DATA_OBJECT",
        tool_id="dev.json_viewer",
        gradient_colors=("#FA8BFF", "#2BD2FF"),
    )
    
    register_tool_manual(
        name="HTTP 客户端",
        description="发送 HTTP 请求，测试 API 接口",
        category="开发工具",
        keywords=[
            "HTTP", "API", "请求", "测试", "客户端", "接口", "调试",
            "REST", "POST", "GET", "PUT", "DELETE", "PATCH",
            "request", "client", "debug", "postman", "curl", "insomnia",
            "接口测试", "api测试", "发送请求"
        ],
        icon="HTTP",
        tool_id="dev.http_client",
        gradient_colors=("#F093FB", "#F5576C"),
    )
    
    register_tool_manual(
        name="WebSocket 客户端",
        description="连接 WebSocket，实时收发消息",
        category="开发工具",
        keywords=[
            "WebSocket", "WS", "实时", "连接", "消息", "客户端", "测试", "调试",
            "socket", "realtime", "chat", "ws", "wss", "websocket",
            "长连接", "双向通信", "实时通信"
        ],
        icon="CABLE",
        tool_id="dev.websocket_client",
        gradient_colors=("#A8EDEA", "#FED6E3"),
    )
    
    register_tool_manual(
        name="编码/解码",
        description="Base64、URL、HTML、Unicode 编解码",
        category="开发工具",
        keywords=[
            "编码", "解码", "Base64", "URL", "HTML", "Unicode",
            "encode", "decode", "转换", "加密", "解密",
            "urlencode", "urldecode", "htmlencode", "htmldecode",
            "base64编码", "url编码", "unicode编码"
        ],
        icon="LOCK_OPEN",
        tool_id="dev.encoder_decoder",
        gradient_colors=("#FFD89B", "#19547B"),
    )
    
    register_tool_manual(
        name="正则表达式测试器",
        description="实时测试正则表达式，可视化匹配结果",
        category="开发工具",
        keywords=[
            "正则", "正则表达式", "匹配", "测试", "验证",
            "regex", "regexp", "pattern", "match", "test", "regular expression",
            "表达式", "提取", "替换", "正则测试"
        ],
        icon="PATTERN",
        tool_id="dev.regex_tester",
        gradient_colors=("#FC466B", "#3F5EFB"),
    )
    
    register_tool_manual(
        name="时间工具",
        description="时间戳转换、时间计算、格式转换",
        category="开发工具",
        keywords=[
            "时间", "时间戳", "日期", "转换", "计算",
            "timestamp", "date", "time", "unix", "convert",
            "格式化", "timezone", "时区", "毫秒", "秒",
            "时间戳转换", "日期转换", "unix时间戳"
        ],
        icon="ACCESS_TIME",
        tool_id="dev.timestamp_tool",
        gradient_colors=("#11998E", "#38EF7D"),
    )
    
    register_tool_manual(
        name="JWT 工具",
        description="解析 JWT Token，查看头部和载荷",
        category="开发工具",
        keywords=[
            "JWT", "Token", "解析", "验证", "认证", "授权",
            "Bearer", "decode", "parse", "auth", "json web token",
            "jwt解析", "token解析", "登录", "身份验证"
        ],
        icon="KEY",
        tool_id="dev.jwt_tool",
        gradient_colors=("#00C9FF", "#92FE9D"),
    )
    
    register_tool_manual(
        name="UUID/随机数生成器",
        description="生成 UUID、随机字符串、随机密码",
        category="开发工具",
        keywords=[
            "UUID", "GUID", "随机", "密码", "生成", "字符串",
            "random", "password", "generate", "string", "unique",
            "随机数", "随机密码", "uuid生成", "密码生成器", "强密码"
        ],
        icon="FINGERPRINT",
        tool_id="dev.uuid_generator",
        gradient_colors=("#F857A6", "#FF5858"),
    )
    
    register_tool_manual(
        name="颜色工具",
        description="颜色格式转换、图片取色器、调色板",
        category="开发工具",
        keywords=[
            "颜色", "色值", "取色", "吸管", "调色板", "图片",
            "color", "HEX", "RGB", "HSL", "HSV", "CMYK",
            "convert", "palette", "pick", "eyedropper", "picker",
            "颜色转换", "颜色选择", "配色", "色卡"
        ],
        icon="PALETTE",
        tool_id="dev.color_tool",
        gradient_colors=("#FF9A9E", "#FAD0C4"),
    )
    
    register_tool_manual(
        name="Markdown 编辑器",
        description="编辑 Markdown，实时预览，导出 HTML",
        category="开发工具",
        keywords=[
            "Markdown", "MD", "预览", "HTML", "格式化", "编辑器", "文档",
            "preview", "editor", "render", "export",
            "markdown预览", "md编辑", "文档编辑"
        ],
        icon="DESCRIPTION",
        tool_id="dev.markdown_viewer",
        gradient_colors=("#A8CABA", "#5D4E6D"),
    )
    
    register_tool_manual(
        name="DNS 查询",
        description="多种记录类型查询、反向查询、批量查询、指定服务器",
        category="开发工具",
        keywords=[
            "DNS", "域名", "解析", "查询", "IP", "反向",
            "domain", "lookup", "resolve", "nslookup", "dig",
            "A", "AAAA", "CNAME", "MX", "TXT", "NS", "SOA",
            "记录", "服务器", "dns查询", "域名解析"
        ],
        icon="DNS",
        tool_id="dev.dns_lookup",
        gradient_colors=("#4CA1AF", "#C4E0E5"),
    )
    
    register_tool_manual(
        name="端口扫描",
        description="端口检测、批量端口、常用端口、范围扫描",
        category="开发工具",
        keywords=[
            "端口", "扫描", "检测", "网络", "批量",
            "port", "scan", "check", "network", "probe",
            "HTTP", "SSH", "MySQL", "Redis", "开放端口", "端口检测"
        ],
        icon="ROUTER",
        tool_id="dev.port_scanner",
        gradient_colors=("#FC466B", "#3F5EFB"),
    )

    register_tool_manual(
        name="数据格式转换",
        description="JSON、YAML、XML、TOML 互转",
        category="开发工具",
        keywords=[
            "JSON", "YAML", "XML", "TOML", "格式", "转换",
            "convert", "format", "transform",
            "xml2json", "json2yaml", "yaml2json", "toml2json",
            "数据转换", "格式互转", "配置文件"
        ],
        icon="SWAP_HORIZ",
        tool_id="dev.format_convert",
        gradient_colors=("#11998E", "#38EF7D"),
    )

    register_tool_manual(
        name="文本对比",
        description="左右分栏对比，逐行高亮差异",
        category="开发工具",
        keywords=[
            "对比", "比较", "文本", "文件", "差异",
            "diff", "compare", "difference", "merge",
            "notepad++", "代码对比", "文本差异", "文件对比"
        ],
        icon="COMPARE",
        tool_id="dev.text_diff",
        gradient_colors=("#3A7BD5", "#00D2FF"),
    )

    register_tool_manual(
        name="加解密工具",
        description="AES, DES, RC4, MD5, SHA 等",
        category="开发工具",
        keywords=[
            "加密", "解密", "密码", "哈希",
            "encrypt", "decrypt", "hash", "crypto", "cipher",
            "md5", "sha", "sha1", "sha256", "sha512",
            "aes", "des", "rc4", "rsa", "base64",
            "加密解密", "哈希计算", "密码学"
        ],
        icon="SECURITY",
        tool_id="dev.crypto_tool",
        gradient_colors=("#2C3E50", "#4CA1AF"),
    )

    register_tool_manual(
        name="SQL 格式化",
        description="格式化/压缩 SQL，支持多种方言",
        category="开发工具",
        keywords=[
            "SQL", "格式化", "美化", "压缩", "数据库", "查询",
            "format", "prettify", "beautify", "minify",
            "MySQL", "PostgreSQL", "Oracle", "SQLite", "sql格式化"
        ],
        icon="CODE",
        tool_id="dev.sql_formatter",
        gradient_colors=("#1FA2FF", "#12D8FA"),
    )

    register_tool_manual(
        name="Cron 表达式",
        description="解析 Cron 表达式，预测执行时间",
        category="开发工具",
        keywords=[
            "Cron", "定时", "任务", "表达式", "时间", "执行",
            "schedule", "crontab", "timer", "job",
            "Linux", "Unix", "定时任务", "cron表达式", "计划任务"
        ],
        icon="SCHEDULE",
        tool_id="dev.cron_tool",
        gradient_colors=("#A770EF", "#CF8BF3"),
    )

    register_tool_manual(
        name="SSL 证书",
        description="在线域名证书检测与本地 PEM/CRT 解析",
        category="开发工具",
        keywords=[
            "ssl", "tls", "证书", "pem", "crt", "https", "过期", "san", "certificate",
        ],
        icon="VERIFIED_USER",
        tool_id="dev.ssl_cert",
        gradient_colors=("#11998E", "#38EF7D"),
    )

    register_tool_manual(
        name="子网计算",
        description="网段计算、子网划分与 IP 归属检测",
        category="开发工具",
        keywords=[
            "ip", "cidr", "子网", "掩码", "网段", "ipv4", "ipv6", "subnet", "netmask",
        ],
        icon="LAN",
        tool_id="dev.subnet_calc",
        gradient_colors=("#3A7BD5", "#00D2FF"),
    )

    register_tool_manual(
        name="JSON 转代码",
        description="生成 TypeScript / Python / Go / Java 模型",
        category="开发工具",
        keywords=[
            "json", "typescript", "pydantic", "dataclass", "go", "java", "struct", "interface", "代码生成",
        ],
        icon="INTEGRATION_INSTRUCTIONS",
        tool_id="dev.json_to_code",
        gradient_colors=("#667EEA", "#764BA2"),
    )

    register_tool_manual(
        name="cURL 转代码",
        description="cURL 命令转为 httpx / requests / fetch / Go",
        category="开发工具",
        keywords=[
            "curl", "http", "httpx", "requests", "fetch", "axios", "go", "转换",
        ],
        icon="TERMINAL",
        tool_id="dev.curl_convert",
        gradient_colors=("#F093FB", "#F5576C"),
    )

    register_tool_manual(
        name="JSON 对比",
        description="JSONPath 表达式查询、语义结构 Diff、扁平/反扁平与 JSON Schema 推导",
        category="开发工具",
        keywords=[
            "json", "jsonpath", "diff", "json对比", "flatten", "扁平化", "json schema", "查询",
        ],
        icon="MANAGE_SEARCH",
        tool_id="dev.json_query_diff",
        gradient_colors=("#4FACFE", "#00F2FE"),
    )

    register_tool_manual(
        name="CSV 表格",
        description="CSV / TSV / JSON / Markdown 表格 / SQL INSERT 互转与去重排序",
        category="开发工具",
        keywords=[
            "csv", "tsv", "json", "markdown", "table", "sql", "insert", "表格", "转换",
        ],
        icon="TABLE_CHART",
        tool_id="dev.csv_tool",
        gradient_colors=("#43E97B", "#38F9D7"),
    )

    register_tool_manual(
        name="URL 解析",
        description="拆解 URL 协议/主机/端口/路径与可视化编辑 Query 参数重组 URL",
        category="开发工具",
        keywords=[
            "url", "uri", "querystring", "query", "解析", "构造", "参数", "encode", "decode",
        ],
        icon="LINK",
        tool_id="dev.url_parser",
        gradient_colors=("#FA709A", "#FEE140"),
    )

    register_tool_manual(
        name="进制转换",
        description="2/8/10/16/Base32/Base58/Base62 互转、补码、位运算、IEEE-754 与存储单位换算",
        category="开发工具",
        keywords=[
            "进制", "二进制", "八进制", "十六进制", "base32", "base58", "base62",
            "位运算", "xor", "ieee754", "radix", "bitwise", "字节", "mib", "gb",
        ],
        icon="CALCULATE",
        tool_id="dev.radix_calc",
        gradient_colors=("#30CFD0", "#330867"),
    )

    register_tool_manual(
        name="密钥生成",
        description="生成 Ed25519/RSA/ECDSA 密钥对、提取 SSH 指纹、HMAC 签名与自签名证书",
        category="开发工具",
        keywords=[
            "ssh", "rsa", "ed25519", "ecdsa", "keygen", "密钥", "指纹", "hmac", "pem", "自签名证书",
        ],
        icon="VPN_KEY",
        tool_id="dev.keygen",
        gradient_colors=("#2C3E50", "#4CA1AF"),
    )

    register_tool_manual(
        name="文本处理",
        description="文本去重/排序/编号/合并统计与 camelCase / snake_case 批量转换",
        category="开发工具",
        keywords=[
            "文本", "去重", "排序", "行号", "统计", "字数", "命名", "camelcase", "snake_case", "pascalcase", "kebab",
        ],
        icon="TEXT_FIELDS",
        tool_id="dev.text_process",
        gradient_colors=("#FF9A9E", "#FAD0C4"),
    )

    register_tool_manual(
        name=".env 工具",
        description=".env / Java .properties / JSON / YAML 互转、对比与敏感值脱敏生成模板",
        category="开发工具",
        keywords=[
            "env", "dotenv", "properties", "环境变量", "配置", "脱敏", "example", "对比",
        ],
        icon="TUNE",
        tool_id="dev.env_tool",
        gradient_colors=("#11998E", "#38EF7D"),
    )

    register_tool_manual(
        name="Mock 数据",
        description="按字段规则批量生成测试用户/订单/商品/日志数据 (JSON / CSV / SQL)",
        category="开发工具",
        keywords=[
            "mock", "假数据", "测试数据", "生成", "faker", "json", "csv", "sql",
        ],
        icon="AUTO_AWESOME",
        tool_id="dev.mock_data",
        gradient_colors=("#A770EF", "#CF8BF3"),
    )

    register_tool_manual(
        name="权限速查",
        description="交互式 chmod 权限计算器与 HTTP 状态码 / MIME / 常用正则速查表",
        category="开发工具",
        keywords=[
            "chmod", "linux", "权限", "755", "644", "http状态码", "mime", "正则", "速查", "cheatsheet",
        ],
        icon="ADMIN_PANEL_SETTINGS",
        tool_id="dev.chmod_cheatsheet",
        gradient_colors=("#F7971E", "#FFD200"),
    )

    register_tool_manual(
        name="端口进程",
        description="查看本机 TCP/UDP 端口占用 PID、进程命令行与 CPU/内存/磁盘状态",
        category="开发工具",
        keywords=[
            "端口占用", "进程", "pid", "lsof", "netstat", "listen", "tcp", "udp", "port", "process", "资源监控",
        ],
        icon="MEMORY",
        tool_id="dev.port_process",
        gradient_colors=("#FC466B", "#3F5EFB"),
    )

    register_tool_manual(
        name="数据库管理",
        description="统一连接 MySQL / PostgreSQL / SQLite，浏览表数据、结构索引 DDL 与执行 SQL",
        category="开发工具",
        keywords=[
            "数据库", "mysql", "mariadb", "postgres", "postgresql", "sqlite", "sqlite3",
            "db", "sql", "表结构", "ddl", "索引", "查表", "数据导出",
        ],
        icon="STORAGE",
        tool_id="dev.sqlite_viewer",
        gradient_colors=("#2193b0", "#6dd5ed"),
    )

    register_tool_manual(
        name="静态服务器",
        description="一键启动本地/局域网 HTTP 共享目录，支持 CORS 与手机扫码访问",
        category="开发工具",
        keywords=["静态服务器", "http server", "局域网", "文件共享", "扫码传文件", "cors"],
        icon="WIFI_TETHERING",
        tool_id="dev.local_server",
        gradient_colors=("#43cea2", "#185a9d"),
    )

    register_tool_manual(
        name="Webhook 抓包",
        description="本地 RequestBin，实时抓取 HTTP 回调并自定义 Mock 响应",
        category="开发工具",
        keywords=["webhook", "抓包", "requestbin", "mock", "回调", "http调试"],
        icon="CELL_TOWER",
        tool_id="dev.webhook_inspector",
        gradient_colors=("#FF512F", "#DD2476"),
    )

    register_tool_manual(
        name="HTTP 压测",
        description="并发基准压测，输出 QPS 与 P50/P90/P95/P99 延迟分布",
        category="开发工具",
        keywords=["压测", "benchmark", "qps", "p99", "并发", "ab", "wrk", "http性能"],
        icon="SPEED",
        tool_id="dev.http_bench",
        gradient_colors=("#F093FB", "#F5576C"),
    )

    register_tool_manual(
        name="TOTP 验证码",
        description="实时生成 6/8 位动态验证码、解析 otpauth:// 与生成绑定二维码",
        category="开发工具",
        keywords=["2fa", "totp", "hotp", "otp", "authenticator", "otpauth", "动态口令", "验证码"],
        icon="PHONELINK_LOCK",
        tool_id="dev.totp_tool",
        gradient_colors=("#00C9FF", "#92FE9D"),
    )

    register_tool_manual(
        name="Docker 转换",
        description="docker run 命令与 docker-compose.yml 双向互转",
        category="开发工具",
        keywords=["docker", "docker run", "docker-compose", "compose", "容器", "yaml"],
        icon="VIEW_IN_AR",
        tool_id="dev.docker_convert",
        gradient_colors=("#3A7BD5", "#00D2FF"),
    )

    register_tool_manual(
        name="配置生成",
        description="可视化生成 Nginx 反代/HTTPS、.gitignore、.editorconfig 与 LICENSE",
        category="开发工具",
        keywords=["nginx", "gitignore", "editorconfig", "license", "反向代理", "配置生成"],
        icon="SETTINGS_APPLICATIONS",
        tool_id="dev.config_gen",
        gradient_colors=("#56ab2f", "#a8e063"),
    )

    register_tool_manual(
        name="ID 工具",
        description="UUID v7 / ULID / Snowflake / ObjectId / NanoID 生成与时间戳反解",
        category="开发工具",
        keywords=["uuid7", "ulid", "snowflake", "雪花id", "objectid", "nanoid", "反解", "分布式id"],
        icon="BADGE",
        tool_id="dev.id_inspector",
        gradient_colors=("#667EEA", "#764BA2"),
    )

    register_tool_manual(
        name="Unicode 检测",
        description="逐字符查看码点与字节，检测清除零宽字符与全角标点问题",
        category="开发工具",
        keywords=["unicode", "零宽字符", "隐形字符", "码点", "utf8", "bom", "全角", "nfkc"],
        icon="FIND_IN_PAGE",
        tool_id="dev.unicode_inspector",
        gradient_colors=("#FF7E5F", "#FEB47B"),
    )

    register_tool_manual(
        name="日志分析",
        description=".log/.jsonl 级别统计、正则过滤、高频报错聚合与字段展开",
        category="开发工具",
        keywords=["日志", "log", "jsonl", "ndjson", "过滤", "error", "分析"],
        icon="ARTICLE",
        tool_id="dev.log_analyzer",
        gradient_colors=("#2C3E50", "#4CA1AF"),
    )

    register_tool_manual(
        name="前端工具",
        description="前端代码压缩格式化、HTML 提纯及毛玻璃/渐变/阴影 CSS 生成",
        category="开发工具",
        keywords=["html", "css", "js", "压缩", "minify", "毛玻璃", "glassmorphism", "渐变", "阴影"],
        icon="STYLE",
        tool_id="dev.web_css_tool",
        gradient_colors=("#A770EF", "#CF8BF3"),
    )

    register_tool_manual(
        name="Token 工具",
        description="离线估算多模型 Token 与费用、RAG 切片、Prompt 模板与版本对比",
        category="开发工具",
        keywords=["llm", "token", "gpt", "claude", "gemini", "rag", "切片", "chunk", "prompt", "费用"],
        icon="AUTO_AWESOME",
        tool_id="dev.llm_token",
        gradient_colors=("#667EEA", "#764BA2"),
    )

    register_tool_manual(
        name="HTTP 代理",
        description="本地代理转发上游 API，实时抓取请求响应并重放导出 cURL",
        category="开发工具",
        keywords=["反向代理", "抓包", "charles", "proxy", "重放", "replay", "curl", "接口调试"],
        icon="SWAP_HORIZ",
        tool_id="dev.reverse_proxy",
        gradient_colors=("#11998E", "#38EF7D"),
    )

    register_tool_manual(
        name="OpenAPI Mock",
        description="解析 OpenAPI/Swagger 生成 TS/Python 客户端并一键启动本地 Mock Server",
        category="开发工具",
        keywords=["openapi", "swagger", "mock", "api文档", "客户端代码", "联调", "mock server"],
        icon="API",
        tool_id="dev.openapi_mock",
        gradient_colors=("#4FACFE", "#00F2FE"),
    )

    register_tool_manual(
        name="HTTP 诊断",
        description="DNS/TCP/TLS/TTFB 瀑布耗时剖析、安全响应头评级与批量 URL 巡检",
        category="开发工具",
        keywords=["链路耗时", "ttfb", "瀑布图", "安全头", "csp", "hsts", "巡检", "http probe"],
        icon="NETWORK_CHECK",
        tool_id="dev.http_probe",
        gradient_colors=("#FF512F", "#DD2476"),
    )

    register_tool_manual(
        name="Hex 查看器",
        description="Offset/Hex/ASCII 视图、文件头魔数识别、字节搜索与数值解码",
        category="开发工具",
        keywords=["hex", "十六进制", "二进制", "魔数", "magic bytes", "偏移", "binary", "文件头"],
        icon="MEMORY",
        tool_id="dev.hex_inspector",
        gradient_colors=("#2C3E50", "#4CA1AF"),
    )

    register_tool_manual(
        name="Git 日志",
        description="按规范提交生成 CHANGELOG.md、贡献者统计与 Patch 补丁剖析",
        category="开发工具",
        keywords=["git", "changelog", "提交统计", "贡献者", "patch", "diff", "conventional commits"],
        icon="ACCOUNT_TREE",
        tool_id="dev.git_changelog",
        gradient_colors=("#F093FB", "#F5576C"),
    )

    register_tool_manual(
        name="Mermaid 表格",
        description="SQL DDL/JSON 生成 Mermaid ER/类图，多格式表格与 HTML→MD",
        category="开发工具",
        keywords=["mermaid", "er图", "类图", "ddl", "表格转换", "latex", "html转markdown", "excel表格"],
        icon="SCHEMA",
        tool_id="dev.mermaid_table",
        gradient_colors=("#56AB2F", "#A8E063"),
    )
    register_tool_manual(
        name="远程连接",
        description="软件内多标签 SSH 终端、FTP 文件管理、VNC 桌面、RDP 预检、IPMI/Redfish BMC 与串口通信调试",
        category="开发工具",
        keywords=[
            "ssh", "ftp", "rdp", "vnc", "ipmi", "bmc", "redfish", "idrac", "ilo", "sol", "带外管理",
            "serial", "串口", "串口调试", "com", "uart", "ttl", "rs232", "rs485", "波特率", "hex",
            "远程连接", "远程桌面", "主机管理", "服务器", "终端", "sftp", "电源控制", "传感器",
            "ssh config", "ssh隧道", "端口转发", "socks5", "mstsc", "屏幕共享", "跳板机", "探活", "多标签",
        ],
        icon="SETTINGS_REMOTE",
        tool_id="dev.remote_manager",
        gradient_colors=("#2B5876", "#4E4376"),
    )
    register_tool_manual(
        name="多云 DNS",
        description="统一管理 Cloudflare/阿里云/腾讯云/华为云/Porkbun DNS 与 DDNS",
        category="开发工具",
        keywords=[
            "dns", "云dns", "域名解析", "cloudflare", "阿里云", "alidns", "腾讯云", "dnspod",
            "华为云", "porkbun", "ddns", "bind zone", "生效核验", "a记录", "cname", "txt",
        ],
        icon="DNS",
        tool_id="dev.cloud_dns",
        gradient_colors=("#00B4DB", "#0083B0"),
    )
    register_tool_manual(
        name="Redis 管理",
        description="非阻塞 SCAN 浏览 Key 前缀树与 TTL，可视化读写五大数据结构及命令终端",
        category="开发工具",
        keywords=[
            "redis", "缓存", "kv", "key", "ttl", "hash", "zset", "stream", "scan", "redis客户端", "redis管理",
        ],
        icon="MEMORY",
        tool_id="dev.redis_manager",
        gradient_colors=("#DC2424", "#4A569D"),
    )
    register_tool_manual(
        name="MCP 调试台",
        description="连接 Streamable HTTP / Stdio / SSE MCP 服务，自动生成 Schema 表单并追踪调用",
        category="开发工具",
        keywords=[
            "mcp", "model context protocol", "inspector", "调试", "stdio", "sse", "agent", "tool call", "jsonrpc",
        ],
        icon="HUB_OUTLINED",
        tool_id="dev.mcp_inspector",
        gradient_colors=("#7F00FF", "#E100FF"),
    )
    register_tool_manual(
        name="Docker 面板",
        description="自动探测本机 Docker / OrbStack / Colima，可视化启停容器与查看实时日志",
        category="开发工具",
        keywords=[
            "docker", "container", "容器", "镜像", "orbstack", "colima", "日志", "docker ps", "docker logs",
        ],
        icon="VIEW_IN_AR_OUTLINED",
        tool_id="dev.docker_panel",
        gradient_colors=("#0072FF", "#00C6FF"),
    )
    register_tool_manual(
        name="HAR 分析",
        description="离线解析浏览器 .har 抓包瀑布流、慢请求阶段耗时、cURL 还原与敏感凭证脱敏",
        category="开发工具",
        keywords=[
            "har", "抓包", "瀑布图", "waterfall", "慢请求", "ttfb", "devtools", "脱敏", "network", "curl",
        ],
        icon="WATERFALL_CHART",
        tool_id="dev.har_analyzer",
        gradient_colors=("#F7971E", "#FFD200"),
    )
    register_tool_manual(
        name="MQTT 客户端",
        description="零依赖 MQTT 3.1.1 实时调试客户端，支持通配符订阅、QoS 0/1 发布与循环模拟器",
        category="开发工具",
        keywords=[
            "mqtt", "mqtts", "物联网", "iot", "broker", "emqx", "mosquitto", "pubsub", "topic", "订阅", "发布",
        ],
        icon="SENSORS",
        tool_id="dev.mqtt_client",
        gradient_colors=("#11998E", "#38EF7D"),
    )
    register_tool_manual(
        name="MTR 路由追踪",
        description="结合 Traceroute 与逐跳持续 Ping / TCP 测速，实时诊断网络丢包率、抖动与瓶颈跳点",
        category="开发工具",
        keywords=[
            "mtr", "traceroute", "tracert", "ping", "tcpping", "路由追踪", "丢包", "抖动", "延迟", "网络诊断",
        ],
        icon="ALT_ROUTE",
        tool_id="dev.mtr_tool",
        gradient_colors=("#3A7BD5", "#00D2FF"),
    )
    register_tool_manual(
        name="GitHub 加速",
        description="免装根证书本地 DoH+TLS 智能直连代理、全域名测速优选 Hosts、一键 Git 加速与链接转换",
        category="开发工具",
        keywords=[
            "github", "fastgithub", "github加速", "git clone", "doh", "hosts", "raw.githubusercontent", "release下载", "ssh 443",
        ],
        icon="ROCKET_LAUNCH_OUTLINED",
        tool_id="dev.github_accel",
        gradient_colors=("#24292E", "#0366D6"),
    )
    register_tool_manual(
        name="FTP / TFTP 服务",
        description="一键托管本地目录为常驻 FTP 文件服务器与 TFTP (UDP 固件刷机/PXE) 服务器",
        category="开发工具",
        keywords=[
            "ftp", "tftp", "ftpd", "tftpd", "ftp服务器", "tftp服务器", "刷机", "固件", "路由器", "pxe", "文件共享",
        ],
        icon="FOLDER_SHARED_OUTLINED",
        tool_id="dev.ftp_server",
        gradient_colors=("#0F766E", "#14B8A6"),
    )

    # ==================== 其他工具 ====================
    register_tool_manual(
        name="Windows更新管理",
        description="管理Windows更新设置，禁用或恢复更新",
        category="其他工具",
        keywords=[
            "Windows", "更新", "管理", "禁用", "恢复", "暂停", "升级",
            "windows update", "disable", "enable", "pause", "stop",
            "关闭更新", "停止更新", "系统更新", "自动更新"
        ],
        icon="UPDATE_DISABLED",
        tool_id="others.windows_update",
        gradient_colors=("#FF6B6B", "#FFA500"),
    )
    
    register_tool_manual(
        name="图片转URL",
        description="上传图片获取分享链接",
        category="其他工具",
        keywords=[
            "图片", "上传", "分享", "链接", "url", "图床",
            "image", "upload", "share", "hosting",
            "图片链接", "图片上传", "在线图片", "外链"
        ],
        icon="LINK",
        tool_id="others.image_to_url",
        gradient_colors=("#667EEA", "#764BA2"),
    )
    
    register_tool_manual(
        name="文件转URL",
        description="上传文件获取分享链接",
        category="其他工具",
        keywords=[
            "文件", "上传", "分享", "链接", "url",
            "file", "upload", "share", "hosting",
            "文件链接", "文件上传", "在线文件", "外链", "网盘"
        ],
        icon="UPLOAD_FILE",
        tool_id="others.file_to_url",
        gradient_colors=("#F093FB", "#F5576C"),
    )
    
    register_tool_manual(
        name="ICP备案查询",
        description="查询域名、APP、小程序的ICP备案信息",
        category="其他工具",
        keywords=[
            "ICP", "备案", "查询", "域名", "企业",
            "APP", "小程序", "快应用", "beian",
            "domain", "query", "search", "网站备案", "备案查询"
        ],
        icon="SEARCH",
        tool_id="others.icp_query",
        gradient_colors=("#43E97B", "#38F9D7"),
    )
    
    register_tool_manual(
        name="AI证件照",
        description="智能抠图换底，一键生成证件照",
        category="其他工具",
        keywords=[
            "证件照", "抠图", "换底", "一寸", "二寸", "AI",
            "签证照", "护照照片", "身份证照", "蓝底", "白底", "红底",
            "id photo", "portrait", "background", "photo",
            "证件", "寸照", "照片", "换背景", "考试", "入学"
        ],
        icon="BADGE",
        tool_id="others.id_photo",
        gradient_colors=("#667EEA", "#764BA2"),
    )
    
    register_tool_manual(
        name="文本翻译",
        description="支持 AI 翻译和 Bing 翻译，多语言互译",
        category="其他工具",
        keywords=[
            "翻译", "translate", "英语", "日语", "韩语", "中文",
            "英文", "日文", "韩文", "法语", "德语", "西班牙语",
            "AI翻译", "Bing翻译", "机器翻译", "多语言", "互译",
            "translation", "language", "chinese", "english", "japanese"
        ],
        icon="TRANSLATE",
        tool_id="others.translate",
        gradient_colors=("#00C9FF", "#92FE9D"),
    )

    register_tool_manual(
        name="PDF 工具",
        description="合并、拆分、删页、旋转、加密、水印与图片互转",
        category="其他工具",
        keywords=[
            "pdf", "合并", "拆分", "旋转", "删页", "加密", "解密", "水印", "提取文本", "图片转pdf",
        ],
        icon="PICTURE_AS_PDF",
        tool_id="others.pdf_tool",
        gradient_colors=("#FF416C", "#FF4B2B"),
    )

    register_tool_manual(
        name="Word 工具",
        description="DOCX 转 Markdown/HTML/文本、提原图与隐私清理",
        category="其他工具",
        keywords=[
            "word", "docx", "markdown", "html", "提取图片", "元数据", "隐私清理", "文档转换",
        ],
        icon="ARTICLE",
        tool_id="others.docx_tool",
        gradient_colors=("#2193b0", "#6dd5ed"),
    )

    register_tool_manual(
        name="批量重命名",
        description="正则替换、递增编号、EXIF/修改日期命名与撤销",
        category="其他工具",
        keywords=[
            "重命名", "批量重命名", "正则", "编号", "exif", "rename", "batch rename",
        ],
        icon="DRIVE_FILE_RENAME_OUTLINE",
        tool_id="others.batch_rename",
        gradient_colors=("#11998E", "#38EF7D"),
    )

    register_tool_manual(
        name="文件哈希",
        description="MD5/SHA256 校验比对与目录重复文件清理",
        category="其他工具",
        keywords=[
            "哈希", "校验", "md5", "sha256", "sha1", "重复文件", "查重", "hash", "checksum", "duplicate",
        ],
        icon="TAG",
        tool_id="others.file_hash",
        gradient_colors=("#667EEA", "#764BA2"),
    )

    register_tool_manual(
        name="工具流水线",
        description="串联多个工具预设一键批处理，支持 MCP 调用",
        category="其他工具",
        keywords=[
            "流水线", "工作流", "批处理", "预设", "自动化", "workflow", "pipeline",
        ],
        icon="ACCOUNT_TREE",
        tool_id="others.workflow",
        gradient_colors=("#F7971E", "#FFD200"),
    )

    register_tool_manual(
        name="代码统计",
        description="生成项目目录结构树并统计各语言文件数与代码/注释/空行数",
        category="其他工具",
        keywords=[
            "目录树", "tree", "代码统计", "行数", "loc", "cloc", "项目结构", "project",
        ],
        icon="FOLDER_SPECIAL",
        tool_id="others.project_stats",
        gradient_colors=("#11998E", "#38EF7D"),
    )

    register_tool_manual(
        name="SVG 压缩",
        description="纯 Python SVG 清理压缩、色板检查及 Data URI / CSS / JSX 生成",
        category="其他工具",
        keywords=[
            "svg", "压缩", "优化", "svgo", "data uri", "jsx", "css", "矢量图",
        ],
        icon="POLYLINE",
        tool_id="others.svg_tool",
        gradient_colors=("#FC466B", "#3F5EFB"),
    )

    register_tool_manual(
        name="压缩包工具",
        description="免解压预览 ZIP/TAR、批量打包与 ZIP 中文文件名乱码修复",
        category="其他工具",
        keywords=["zip", "tar", "压缩包", "解压", "乱码修复", "gbk", "archive", "打包"],
        icon="FOLDER_ZIP",
        tool_id="others.archive_tool",
        gradient_colors=("#3A7BD5", "#00D2FF"),
    )

    register_tool_manual(
        name="目录同步",
        description="双目录差异比对、Dry-Run 预览与单向增量同步",
        category="其他工具",
        keywords=["目录对比", "同步", "sync", "diff", "文件夹比对", "备份", "增量"],
        icon="SYNC",
        tool_id="others.dir_sync",
        gradient_colors=("#43cea2", "#185a9d"),
    )

    register_tool_manual(
        name="磁盘分析",
        description="扫描目录体积排行、扩展名占比、大文件与空目录定位",
        category="其他工具",
        keywords=["磁盘分析", "空间占用", "大文件", "清理", "空目录", "disk", "du", "体积"],
        icon="PIE_CHART",
        tool_id="others.disk_analyzer",
        gradient_colors=("#FF512F", "#DD2476"),
    )

    register_tool_manual(
        name="文件加密",
        description="PBKDF2 + AES-256-GCM 认证加密任意文件 (.mtenc)，防篡改",
        category="其他工具",
        keywords=["文件加密", "解密", "aes-gcm", "保险箱", "mtenc", "encrypt", "vault"],
        icon="ENHANCED_ENCRYPTION",
        tool_id="others.file_encrypt",
        gradient_colors=("#2C3E50", "#4CA1AF"),
    )

    register_tool_manual(
        name="信息脱敏",
        description="自动打码手机号/身份证/邮箱/IP/API Key/JWT 方便安全分享",
        category="其他工具",
        keywords=["脱敏", "打码", "隐私", "pii", "redact", "手机号", "身份证", "api key"],
        icon="PRIVACY_TIP",
        tool_id="others.pii_redact",
        gradient_colors=("#FF7E5F", "#FEB47B"),
    )

    register_tool_manual(
        name="代码片段",
        description="本地持久化管理常用命令、SQL、Prompt 与代码片段",
        category="其他工具",
        keywords=["代码片段", "收藏夹", "snippet", "常用命令", "prompt", "模板"],
        icon="BOOKMARKS",
        tool_id="others.snippet_vault",
        gradient_colors=("#A770EF", "#CF8BF3"),
    )

    register_tool_manual(
        name="单位换算",
        description="CSS (px/rem/vw)、物理单位换算与安全科学公式计算器",
        category="其他工具",
        keywords=["单位换算", "计算器", "css", "rem", "px", "vw", "温度", "长度", "数学表达式"],
        icon="STRAIGHTEN",
        tool_id="others.unit_calc",
        gradient_colors=("#00C9FF", "#92FE9D"),
    )

    register_tool_manual(
        name="剪贴板历史",
        description="本地剪贴板历史搜索置顶，自动识别内容一键发送到对应工具",
        category="其他工具",
        keywords=["剪贴板", "历史", "clipboard", "智能识别", "路由", "粘贴板"],
        icon="CONTENT_PASTE_SEARCH",
        tool_id="others.clipboard_history",
        gradient_colors=("#667EEA", "#764BA2"),
    )

    register_tool_manual(
        name="目录监控",
        description="监听指定文件夹新文件落盘，自动执行预设批处理工作流",
        category="其他工具",
        keywords=["目录监控", "文件夹监听", "watcher", "自动化", "流水线", "auto pipeline"],
        icon="RADAR",
        tool_id="others.folder_watcher",
        gradient_colors=("#11998E", "#38EF7D"),
    )

    register_tool_manual(
        name="全文检索",
        description="高速检索代码/文本/PDF/DOCX 内容，支持 Dry-Run 批量替换",
        category="其他工具",
        keywords=["全文检索", "搜索", "ripgrep", "grep", "批量替换", "pdf搜索", "docx搜索", "fulltext"],
        icon="MANAGE_SEARCH",
        tool_id="others.fulltext_search",
        gradient_colors=("#FF512F", "#DD2476"),
    )

    register_tool_manual(
        name="数据图表",
        description="分组统计 SUM/AVG/COUNT，离线渲染高清柱状/折线/饼图 PNG",
        category="其他工具",
        keywords=["图表", "柱状图", "折线图", "饼图", "聚合", "csv统计", "chart", "pivot"],
        icon="BAR_CHART",
        tool_id="others.data_chart",
        gradient_colors=("#4FACFE", "#00F2FE"),
    )

    register_tool_manual(
        name="密钥分片",
        description="M-of-N 门限密钥分片与二维码恢复卡，本地口令熵值体检",
        category="其他工具",
        keywords=["shamir", "密钥分片", "秘密共享", "助记词", "应急卡", "密码强度", "口令体检", "熵值"],
        icon="SECURITY",
        tool_id="others.shamir_secret",
        gradient_colors=("#2C3E50", "#4CA1AF"),
    )

    register_tool_manual(
        name="Hosts 与时区",
        description="多套 Hosts 环境管理校验，全球会议黄金时段对齐与工作日差",
        category="其他工具",
        keywords=["hosts", "switchhosts", "时区", "世界时钟", "跨国会议", "工作日", "timezone"],
        icon="PUBLIC",
        tool_id="others.hosts_timezone",
        gradient_colors=("#F093FB", "#F5576C"),
    )
    register_tool_manual(
        name="局域网快传",
        description="手机扫码双向互传大文件/相册照片与共享文本剪贴板，支持一次性 PIN 码防蹭网",
        category="其他工具",
        keywords=[
            "局域网快传", "快传", "手机传文件", "扫码传照片", "隔空投送", "airdrop", "localsend",
            "共享剪贴板", "互传", "lan transfer",
        ],
        icon="WIFI_TETHERING",
        tool_id="others.lan_transfer",
        gradient_colors=("#00C6FF", "#0072FF"),
    )
    register_tool_manual(
        name="Excel 工具",
        description="免装 Office 预览多工作表 .xlsx，支持与 CSV/JSON/SQL/MD 互转及多表合并拆分",
        category="其他工具",
        keywords=[
            "excel", "xlsx", "工作表", "sheet", "表格预览", "合并excel", "拆分excel",
            "excel转csv", "excel转json", "csv转excel", "电子表格",
        ],
        icon="TABLE_VIEW",
        tool_id="others.excel_tool",
        gradient_colors=("#11998E", "#38EF7D"),
    )
    register_tool_manual(
        name="系统监控",
        description="实时监控 CPU 分核热力、内存与交换分区、实时上下行网速、网卡 IP 与 Top 进程",
        category="其他工具",
        keywords=[
            "系统监控", "cpu", "内存", "网速", "磁盘", "进程", "top", "htop", "活动监视器", "任务管理器", "本机ip",
        ],
        icon="MONITOR_HEART_OUTLINED",
        tool_id="others.system_monitor",
        gradient_colors=("#FF416C", "#FF4B2B"),
    )
    register_tool_manual(
        name="PPT 与电子书",
        description="免装 Office 提取 .pptx / .epub 正文备注转 Markdown、导出原图及 Markdown 生成 PPTX",
        category="其他工具",
        keywords=[
            "ppt", "pptx", "epub", "电子书", "幻灯片", "演讲者备注", "提取图片", "markdown转ppt", "演示文稿",
        ],
        icon="SLIDESHOW_OUTLINED",
        tool_id="others.pptx_epub_tool",
        gradient_colors=("#EB3349", "#F45C43"),
    )
    register_tool_manual(
        name="随手记事本",
        description="支持系统级全局快捷键随处呼出悬浮便签、贴屏置顶、实时自动保存、多笔记检索与 Markdown 预览",
        category="其他工具",
        keywords=[
            "记事本", "便签", "随手记", "笔记", "备忘录", "草稿", "悬浮便签", "贴屏",
            "notepad", "note", "scratchpad", "memo", "sticky", "markdown笔记",
        ],
        icon="EDIT_NOTE_ROUNDED",
        tool_id="others.notepad",
        gradient_colors=("#4776E6", "#8E54E9"),
    )
    register_tool_manual(
        name="定时提醒",
        description="倒计时、单次定点与每日/工作日/间隔循环系统桌面通知及右上角悬浮提醒卡，支持后台常驻守候",
        category="其他工具",
        keywords=[
            "定时", "提醒", "闹钟", "桌面通知", "倒计时", "番茄钟", "久坐", "喝水", "日程", "待办",
            "reminder", "alarm", "timer", "notification", "pomodoro", "countdown", "schedule",
        ],
        icon="ALARM_ON_ROUNDED",
        tool_id="others.reminder",
        gradient_colors=("#FF8008", "#FFC837"),
    )
    register_tool_manual(
        name="滚动长截图拼接",
        description="自动剔除固定顶底栏、去重并无缝羽化拼接纵向/横向滚动截图",
        category="图片处理",
        keywords=[
            "长截图", "滚动截图", "拼接长图", "接缝", "去重", "scroll stitch", "long screenshot",
        ],
        icon="VIEW_AGENDA_OUTLINED",
        tool_id="image.scroll_stitch",
        gradient_colors=("#11998E", "#38EF7D"),
    )
    register_tool_manual(
        name="实时会议纪要",
        description="麦克风离线实时听写，一键导出 MD/SRT 并提炼纪要与待办提醒",
        category="媒体处理",
        keywords=[
            "会议纪要", "实时转写", "实时字幕", "听写", "录音转文字", "live transcribe", "meeting notes", "麦克风",
        ],
        icon="RECORD_VOICE_OVER_OUTLINED",
        tool_id="audio.live_transcribe",
        gradient_colors=("#00B4DB", "#0083B0"),
    )
    register_tool_manual(
        name="Git 工作台",
        description="分支切换、暂存提交、可视化 Diff、Stash 与 AI Commit 建议",
        category="开发工具",
        keywords=[
            "git", "diff", "commit", "branch", "stash", "版本控制", "提交", "代码审查", "ai commit",
        ],
        icon="MERGE_TYPE_ROUNDED",
        tool_id="dev.git_workbench",
        gradient_colors=("#F1502F", "#6E5494"),
    )
    register_tool_manual(
        name="Nginx / Compose 工具",
        description="模板生成、语法/端口冲突/安全头体检与路由拓扑可视化",
        category="开发工具",
        keywords=[
            "nginx", "docker compose", "compose", "反向代理", "配置检查", "端口冲突", "yaml", "infra",
        ],
        icon="SETTINGS_ETHERNET_ROUNDED",
        tool_id="dev.infra_config_tool",
        gradient_colors=("#009639", "#2496ED"),
    )
    register_tool_manual(
        name="屏幕贴图与标注",
        description="截图置顶悬浮贴屏、滚轮缩放改透明度，支持框线/箭头/马赛克/文字标注",
        category="其他工具",
        keywords=[
            "贴图", "截图", "标注", "马赛克", "置顶", "snipaste", "pin", "screenshot", "annotate",
        ],
        icon="PUSH_PIN_OUTLINED",
        tool_id="others.screen_pin",
        gradient_colors=("#EC008C", "#FC6767"),
    )
    register_tool_manual(
        name="取色器与标尺",
        description="放大镜屏幕吸色（多格式代码复制）与拖拽测量屏幕像素间距",
        category="其他工具",
        keywords=[
            "取色", "吸色", "取色器", "标尺", "像素测量", "tailwind", "hex", "rgb", "color picker", "ruler",
        ],
        icon="COLORIZE_ROUNDED",
        tool_id="others.screen_ruler_picker",
        gradient_colors=("#3B82F6", "#8B5CF6"),
    )
    register_tool_manual(
        name="发票批量汇总",
        description="离线识别电子 PDF/拍照发票与行程单，重复检测并导出带公式 Excel",
        category="其他工具",
        keywords=[
            "发票", "报销", "票据", "增值税", "全电票", "行程单", "excel", "汇总", "查重", "invoice",
        ],
        icon="RECEIPT_LONG_OUTLINED",
        tool_id="others.invoice_extractor",
        gradient_colors=("#0BA360", "#3CBA92"),
    )
