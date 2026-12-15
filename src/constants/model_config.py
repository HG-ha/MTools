# -*- coding: utf-8 -*-
"""背景移除模型配置。

定义所有可用的背景移除模型及其参数。
"""

from dataclasses import dataclass
from typing import Final


@dataclass
class ModelInfo:
    """模型信息数据类。
    
    Attributes:
        name: 模型名称
        display_name: 显示名称
        url: 下载链接
        size_mb: 文件大小(MB)
        quality: 质量描述
        performance: 性能描述
        filename: 文件名
        version: 版本号
        invert_output: 是否反转输出 (True=模型输出伴奏, False=模型输出人声)
    """
    name: str
    display_name: str
    url: str
    size_mb: int
    quality: str
    performance: str
    filename: str
    version: str = "1.4"
    invert_output: bool = False  # 默认模型输出人声


# 所有可用的背景移除模型
BACKGROUND_REMOVAL_MODELS: Final[dict[str, ModelInfo]] = {
    "rmbg_1.4_quantized": ModelInfo(
        name="rmbg_1.4_quantized",
        display_name="RMBG 1.4 量化版（推荐）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/background_removal/RMBG/1.4/model_quantized.onnx",
        size_mb=44,
        quality="中等质量",
        performance="速度快、内存占用低",
        filename="model_quantized.onnx",
        version="1.4"
    ),
    "rmbg_1.4_fp16": ModelInfo(
        name="rmbg_1.4_fp16",
        display_name="RMBG 1.4 半精度",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/background_removal/RMBG/1.4/model_fp16.onnx",
        size_mb=88,
        quality="良好质量",
        performance="速度较快、内存适中",
        filename="model_fp16.onnx",
        version="1.4"
    ),
    "rmbg_1.4_standard": ModelInfo(
        name="rmbg_1.4_standard",
        display_name="RMBG 1.4 标准版",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/background_removal/RMBG/1.4/model.onnx",
        size_mb=176,
        quality="高质量",
        performance="速度中等、内存占用中",
        filename="model.onnx",
        version="1.4"
    ),
    "rmbg_2.0_q4": ModelInfo(
        name="rmbg_2.0_q4",
        display_name="RMBG 2.0 Q4",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/background_removal/RMBG/2.0/model_q4.onnx",
        size_mb=350,
        quality="优秀质量",
        performance="速度较快、内存占用适中",
        filename="model_q4.onnx",
        version="2.0"
    ),
    "rmbg_2.0_q4f16": ModelInfo(
        name="rmbg_2.0_q4f16",
        display_name="RMBG 2.0 Q4F16",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/background_removal/RMBG/2.0/model_q4f16.onnx",
        size_mb=234,
        quality="优秀质量",
        performance="速度较慢、内存占用高",
        filename="model_q4f16.onnx",
        version="2.0"
    ),
    "rmbg_2.0_int8": ModelInfo(
        name="rmbg_2.0_int8",
        display_name="RMBG 2.0 INT8",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/background_removal/RMBG/2.0/model_int8.onnx",
        size_mb=366,
        quality="极高质量",
        performance="速度慢、内存占用很高",
        filename="model_int8.onnx",
        version="2.0"
    ),
    "rmbg_2.0_standard": ModelInfo(
        name="rmbg_2.0_standard",
        display_name="RMBG 2.0 标准版（最佳质量）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/background_removal/RMBG/2.0/model.onnx",
        size_mb=1024,
        quality="最佳质量",
        performance="速度很慢、内存占用非常高",
        filename="model.onnx",
        version="2.0"
    ),
    "birefnet_fp16": ModelInfo(
        name="birefnet_fp16",
        display_name="BiRefNet FP16（高精度）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/background_removal/birefnet/1.0/model_fp16.onnx",
        size_mb=490,
        quality="极高质量",
        performance="速度较慢、内存占用高",
        filename="model_fp16.onnx",
        version="birefnet_1.0"
    ),
    "birefnet_standard": ModelInfo(
        name="birefnet_standard",
        display_name="BiRefNet 标准版（顶级质量）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/background_removal/birefnet/1.0/model.onnx",
        size_mb=973,
        quality="顶级质量",
        performance="速度很慢、内存占用极高",
        filename="model.onnx",
        version="birefnet_1.0"
    ),
}

# 默认模型（使用原本的 RMBG 1.4 量化版模型）
DEFAULT_MODEL_KEY: Final[str] = "rmbg_1.4_quantized"


# 人声分离模型配置
VOCAL_SEPARATION_MODELS: Final[dict[str, ModelInfo]] = {
    "kim_vocal_2": ModelInfo(
        name="kim_vocal_2",
        display_name="Kim Vocal 2（推荐）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/Kim_Vocal_2.onnx",
        size_mb=50,
        quality="高质量人声分离 - 专为人声优化",
        performance="速度快、人声清晰、乐器残留少",
        filename="Kim_Vocal_2.onnx",
        version="1.0"
    ),
    "uvr_mdx_net_voc_ft": ModelInfo(
        name="uvr_mdx_net_voc_ft",
        display_name="UVR MDX-NET Voc FT",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/UVR_MDXNET_KARA_2.onnx",
        size_mb=50,
        quality="高质量卡拉OK伴奏制作",
        performance="适合提取清晰人声、制作卡拉OK",
        filename="UVR_MDXNET_KARA_2.onnx",
        version="1.0",
        invert_output=True  # 此模型输出伴奏，需要反转
    ),
    "uvr_mdx_net_inst_main": ModelInfo(
        name="uvr_mdx_net_inst_main",
        display_name="UVR MDX-NET Main",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/UVR_MDXNET_Main.onnx",
        size_mb=50,
        quality="通用场景 - 稳定可靠",
        performance="适合各类音乐风格、兼容性强、不易出错",
        filename="UVR_MDXNET_Main.onnx",
        version="1.0"
    ),
    "uvr_mdx_net_inst_1": ModelInfo(
        name="uvr_mdx_net_inst_1",
        display_name="UVR MDX-NET Inst 1",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/UVR-MDX-NET-Inst_1.onnx",
        size_mb=50,
        quality="纯伴奏提取 - 保留乐器细节",
        performance="伴奏质量高、适合音乐制作",
        filename="UVR-MDX-NET-Inst_1.onnx",
        version="1.0",
        invert_output=True  # 此模型输出伴奏
    ),
    "uvr_mdx_net_inst_2": ModelInfo(
        name="uvr_mdx_net_inst_2",
        display_name="UVR MDX-NET Inst 2",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/UVR-MDX-NET-Inst_2.onnx",
        size_mb=50,
        quality="伴奏提取 - 平衡版",
        performance="人声与伴奏分离均衡",
        filename="UVR-MDX-NET-Inst_2.onnx",
        version="1.0",
        invert_output=True  # 此模型输出伴奏
    ),
    "uvr_mdx_net_inst_3": ModelInfo(
        name="uvr_mdx_net_inst_3",
        display_name="UVR MDX-NET Inst 3",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/UVR-MDX-NET-Inst_3.onnx",
        size_mb=50,
        quality="伴奏提取 - 增强版",
        performance="更干净的伴奏分离",
        filename="UVR-MDX-NET-Inst_3.onnx",
        version="1.0",
        invert_output=True  # 此模型输出伴奏
    ),
    "uvr_mdx_net_inst_hq_1": ModelInfo(
        name="uvr_mdx_net_inst_hq_1",
        display_name="UVR MDX-NET Inst HQ 1",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/UVR-MDX-NET-Inst_HQ_1.onnx",
        size_mb=50,
        quality="高质量伴奏提取",
        performance="HQ版本、音质更佳",
        filename="UVR-MDX-NET-Inst_HQ_1.onnx",
        version="1.0",
        invert_output=True  # 此模型输出伴奏
    ),
    "uvr_mdx_net_inst_hq_2": ModelInfo(
        name="uvr_mdx_net_inst_hq_2",
        display_name="UVR MDX-NET Inst HQ 2",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/UVR-MDX-NET-Inst_HQ_2.onnx",
        size_mb=50,
        quality="高质量伴奏提取 - 改进版",
        performance="比 HQ 1 更好的分离效果",
        filename="UVR-MDX-NET-Inst_HQ_2.onnx",
        version="1.0",
        invert_output=True  # 此模型输出伴奏
    ),
    "uvr_mdx_net_inst_hq_3": ModelInfo(
        name="uvr_mdx_net_inst_hq_3",
        display_name="UVR MDX-NET Inst HQ 3（高质量）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/UVR-MDX-NET-Inst_HQ_3.onnx",
        size_mb=50,
        quality="顶级伴奏提取质量",
        performance="最佳音质、伴奏最干净",
        filename="UVR-MDX-NET-Inst_HQ_3.onnx",
        version="1.0",
        invert_output=True  # 此模型输出伴奏
    ),
    "kim_inst": ModelInfo(
        name="kim_inst",
        display_name="Kim Inst",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/vocal_separation/Kim_Inst.onnx",
        size_mb=50,
        quality="Kim系列 - 伴奏专用",
        performance="与Kim Vocal 2配套使用",
        filename="Kim_Inst.onnx",
        version="1.0",
        invert_output=True  # 此模型输出伴奏
    ),
}

# 默认人声分离模型
DEFAULT_VOCAL_MODEL_KEY: Final[str] = "kim_vocal_2"


# 图像增强模型配置（Real-ESRGAN）
@dataclass
class ImageEnhanceModelInfo(ModelInfo):
    """图像增强模型信息（扩展ModelInfo以支持多文件）。
    
    Attributes:
        data_url: 权重数据文件的下载链接（用于大型模型）
        data_filename: 权重数据文件名
        scale: 放大倍数（默认倍率）
        min_scale: 最小支持的放大倍率
        max_scale: 最大支持的放大倍率
        support_custom_scale: 是否支持自定义放大倍率
    """
    data_url: str = ""
    data_filename: str = ""
    scale: int = 4
    min_scale: float = 1.0
    max_scale: float = 4.0
    support_custom_scale: bool = True


IMAGE_ENHANCE_MODELS: Final[dict[str, ImageEnhanceModelInfo]] = {
    # Real-ESRGAN x4 系列
    "RealESRGAN_x4plus": ImageEnhanceModelInfo(
        name="RealESRGAN_x4plus",
        display_name="Real-ESRGAN x4plus（推荐）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/RealESRGAN_x4plus.onnx",
        data_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/RealESRGAN_x4plus.onnx.data",
        size_mb=67,
        quality="高质量真实照片超分辨率",
        performance="4倍放大、适合真实照片、通用场景",
        filename="RealESRGAN_x4plus.onnx",
        data_filename="RealESRGAN_x4plus.onnx.data",
        version="x4plus",
        scale=4,
        min_scale=1.0,
        max_scale=4.0,
        support_custom_scale=True
    ),
    "RealESRGAN_x4plus_anime_6B": ImageEnhanceModelInfo(
        name="RealESRGAN_x4plus_anime_6B",
        display_name="Real-ESRGAN x4plus Anime（动漫专用）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/RealESRGAN_x4plus_anime_6B.onnx",
        data_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/RealESRGAN_x4plus_anime_6B.onnx.data",
        size_mb=18,
        quality="动漫/插画专用超分辨率",
        performance="4倍放大、针对动漫和插画优化",
        filename="RealESRGAN_x4plus_anime_6B.onnx",
        data_filename="RealESRGAN_x4plus_anime_6B.onnx.data",
        version="x4plus_anime",
        scale=4,
        min_scale=1.0,
        max_scale=4.0,
        support_custom_scale=True
    ),
    # "RealESRGAN_x2plus": ImageEnhanceModelInfo(
    #     name="RealESRGAN_x2plus",
    #     display_name="Real-ESRGAN x2plus（2倍）",
    #     url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/RealESRGAN_x2plus.onnx",
    #     data_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/RealESRGAN_x2plus.onnx.data",
    #     size_mb=67,
    #     quality="2倍高质量超分辨率（暂时禁用：输入通道不兼容）",
    #     performance="2倍放大、速度更快、适合轻度增强",
    #     filename="RealESRGAN_x2plus.onnx",
    #     data_filename="RealESRGAN_x2plus.onnx.data",
    #     version="x2plus",
    #     scale=2,
    #     min_scale=1.0,
    #     max_scale=2.0,
    #     support_custom_scale=True
    # ),
    "RealESRNet_x4plus": ImageEnhanceModelInfo(
        name="RealESRNet_x4plus",
        display_name="Real-ESRNet x4plus（无GAN）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/RealESRNet_x4plus.onnx",
        data_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/RealESRNet_x4plus.onnx.data",
        size_mb=67,
        quality="4倍超分辨率（无GAN锐化）",
        performance="4倍放大、更自然柔和、适合保守增强",
        filename="RealESRNet_x4plus.onnx",
        data_filename="RealESRNet_x4plus.onnx.data",
        version="esrnet_x4plus",
        scale=4,
        min_scale=1.0,
        max_scale=4.0,
        support_custom_scale=True
    ),
    
    # Real-ESRGAN V3 系列（轻量级）
    "realesr-general-x4v3": ImageEnhanceModelInfo(
        name="realesr-general-x4v3",
        display_name="Real-ESRGAN General x4 V3（通用）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/realesr-general-x4v3.onnx",
        data_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/realesr-general-x4v3.onnx.data",
        size_mb=5,
        quality="通用4倍超分辨率（轻量）",
        performance="4倍放大、速度快、体积小、通用场景",
        filename="realesr-general-x4v3.onnx",
        data_filename="realesr-general-x4v3.onnx.data",
        version="general_x4v3",
        scale=4,
        min_scale=1.0,
        max_scale=4.0,
        support_custom_scale=True
    ),
    "realesr-general-wdn-x4v3": ImageEnhanceModelInfo(
        name="realesr-general-wdn-x4v3",
        display_name="Real-ESRGAN General WDN x4 V3（降噪）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/realesr-general-wdn-x4v3.onnx",
        data_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/realesr-general-wdn-x4v3.onnx.data",
        size_mb=5,
        quality="通用4倍超分+降噪（轻量）",
        performance="4倍放大、降噪处理、适合有噪点的图片",
        filename="realesr-general-wdn-x4v3.onnx",
        data_filename="realesr-general-wdn-x4v3.onnx.data",
        version="general_wdn_x4v3",
        scale=4,
        min_scale=1.0,
        max_scale=4.0,
        support_custom_scale=True
    ),
    "realesr-animevideov3": ImageEnhanceModelInfo(
        name="realesr-animevideov3",
        display_name="Real-ESRGAN Anime Video V3（动漫视频）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/realesr-animevideov3.onnx",
        data_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/upscayl/realesr-animevideov3.onnx.data",
        size_mb=3,
        quality="动漫视频专用（超轻量）",
        performance="4倍放大、针对动漫视频优化、极速处理",
        filename="realesr-animevideov3.onnx",
        data_filename="realesr-animevideov3.onnx.data",
        version="animevideov3",
        scale=4,
        min_scale=1.0,
        max_scale=4.0,
        support_custom_scale=True
    ),
}

# 默认图像增强模型
DEFAULT_ENHANCE_MODEL_KEY: Final[str] = "RealESRGAN_x4plus"


# 视频插帧模型配置（RIFE）
@dataclass
class FrameInterpolationModelInfo(ModelInfo):
    """视频插帧模型信息。
    
    Attributes:
        precision: 精度类型（fp32/fp16）
        ensemble: 是否使用集成模式
        optimized_for: 优化场景（真人/动漫）
        recommended: 是否推荐
        vram_usage: 显存占用描述
    """
    precision: str = "fp32"
    ensemble: bool = False
    optimized_for: str = "通用"
    recommended: bool = False
    vram_usage: str = "中等"


FRAME_INTERPOLATION_MODELS: Final[dict[str, FrameInterpolationModelInfo]] = {
    # RIFE 4.9 - 真人视频优化
    "rife49_fast": FrameInterpolationModelInfo(
        name="rife49_fast",
        display_name="RIFE 4.9 快速版（推荐）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/RIFE/rife49_ensembleFalse_op18_fp16_clamp_sim.onnx",
        size_mb=11,
        quality="高质量",
        performance="极速 | 显存占用低",
        filename="rife49_ensembleFalse_op18_fp16_clamp_sim.onnx",
        version="v4.9",
        precision="fp16",
        ensemble=False,
        optimized_for="真人视频",
        recommended=True,
        vram_usage="低 (2-3GB)"
    ),
    "rife49_standard": FrameInterpolationModelInfo(
        name="rife49_standard",
        display_name="RIFE 4.9 标准版",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/RIFE/rife49_ensembleFalse_op18_clamp_sim.onnx",
        size_mb=21,
        quality="高质量",
        performance="快速 | 显存占用中等",
        filename="rife49_ensembleFalse_op18_clamp_sim.onnx",
        version="v4.9",
        precision="fp32",
        ensemble=False,
        optimized_for="真人视频",
        recommended=False,
        vram_usage="中等 (3-4GB)"
    ),
    "rife49_quality": FrameInterpolationModelInfo(
        name="rife49_quality",
        display_name="RIFE 4.9 高质量版",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/RIFE/rife49_ensembleTrue_op18_clamp_sim.onnx",
        size_mb=21,
        quality="极致质量",
        performance="较快 | 显存占用中等",
        filename="rife49_ensembleTrue_op18_clamp_sim.onnx",
        version="v4.9",
        precision="fp32",
        ensemble=True,
        optimized_for="真人视频",
        recommended=False,
        vram_usage="中等 (4-6GB)"
    ),
    "rife49_quality_fp16": FrameInterpolationModelInfo(
        name="rife49_quality_fp16",
        display_name="RIFE 4.9 高质量FP16版",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/RIFE/rife49_ensembleTrue_op18_fp16_clamp_sim.onnx",
        size_mb=11,
        quality="极致质量",
        performance="快速 | 显存占用低",
        filename="rife49_ensembleTrue_op18_fp16_clamp_sim.onnx",
        version="v4.9",
        precision="fp16",
        ensemble=True,
        optimized_for="真人视频",
        recommended=False,
        vram_usage="低 (3-4GB)"
    ),
    
    # RIFE 4.8 - 动漫视频优化
    "rife48_anime_fast": FrameInterpolationModelInfo(
        name="rife48_anime_fast",
        display_name="RIFE 4.8 动漫快速版",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/RIFE/rife48_ensembleFalse_op18_fp16_clamp_sim.onnx",
        size_mb=11,
        quality="高质量",
        performance="极速 | 显存占用低",
        filename="rife48_ensembleFalse_op18_fp16_clamp_sim.onnx",
        version="v4.8",
        precision="fp16",
        ensemble=False,
        optimized_for="动漫视频",
        recommended=False,
        vram_usage="低 (2-3GB)"
    ),
    "rife48_anime_standard": FrameInterpolationModelInfo(
        name="rife48_anime_standard",
        display_name="RIFE 4.8 动漫标准版",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/RIFE/rife48_ensembleFalse_op18_clamp_sim.onnx",
        size_mb=21,
        quality="高质量",
        performance="快速 | 显存占用中等",
        filename="rife48_ensembleFalse_op18_clamp_sim.onnx",
        version="v4.8",
        precision="fp32",
        ensemble=False,
        optimized_for="动漫视频",
        recommended=False,
        vram_usage="中等 (3-4GB)"
    ),
    "rife48_anime_quality": FrameInterpolationModelInfo(
        name="rife48_anime_quality",
        display_name="RIFE 4.8 动漫高质量版",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/RIFE/rife48_ensembleTrue_op18_clamp_sim.onnx",
        size_mb=21,
        quality="极致质量",
        performance="较快 | 显存占用中等",
        filename="rife48_ensembleTrue_op18_clamp_sim.onnx",
        version="v4.8",
        precision="fp32",
        ensemble=True,
        optimized_for="动漫视频",
        recommended=False,
        vram_usage="中等 (4-6GB)"
    ),
}

# 默认插帧模型
DEFAULT_INTERPOLATION_MODEL_KEY: Final[str] = "rife49_fast"


@dataclass
class SenseVoiceModelInfo:
    """SenseVoice/Paraformer 模型信息数据类。
    
    Attributes:
        name: 模型名称
        display_name: 显示名称
        model_url: 模型文件下载链接
        tokens_url: tokens.txt 下载链接
        size_mb: 文件大小(MB)
        quality: 质量描述
        performance: 性能描述
        model_filename: 模型文件名
        tokens_filename: tokens 文件名
        language_support: 支持的语言
        version: 版本号
        model_type: 模型类型（sensevoice/paraformer）
    """
    name: str
    display_name: str
    model_url: str
    tokens_url: str
    size_mb: int
    quality: str
    performance: str
    model_filename: str = "model.onnx"
    tokens_filename: str = "tokens.txt"
    language_support: str = "中文、英文"
    version: str = "2024-07-17"
    model_type: str = "sensevoice"


@dataclass
class WhisperModelInfo:
    """Whisper 模型信息数据类。
    
    Attributes:
        name: 模型名称
        display_name: 显示名称
        encoder_url: 编码器模型下载链接
        decoder_url: 解码器模型下载链接
        config_url: tokens.txt 下载链接
        size_mb: 总文件大小(MB)
        quality: 质量描述
        performance: 性能描述
        encoder_filename: 编码器文件名
        decoder_filename: 解码器文件名
        config_filename: 配置文件名（通常是 tokens.txt）
        language_support: 支持的语言
        version: 版本号
        precision: 精度类型（fp32/int8）
        encoder_weights_url: 编码器外部权重文件URL（可选，用于 large-v3 等）
        decoder_weights_url: 解码器外部权重文件URL（可选，用于 large-v3 等）
        encoder_weights_filename: 编码器外部权重文件名（可选）
        decoder_weights_filename: 解码器外部权重文件名（可选）
    """
    name: str
    display_name: str
    encoder_url: str
    decoder_url: str
    config_url: str
    size_mb: int
    quality: str
    performance: str
    encoder_filename: str
    decoder_filename: str
    config_filename: str = "tokens.txt"
    language_support: str = "99种语言（中文、英文等）"
    version: str = "large-v3"
    precision: str = "int8"
    encoder_weights_url: str = ""
    decoder_weights_url: str = ""
    encoder_weights_filename: str = ""
    decoder_weights_filename: str = ""


# 所有可用的 Whisper 语音识别模型
# 使用 sherpa-onnx 推理引擎，兼容 opset <= 10 的模型
# 官方模型下载: https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models
WHISPER_MODELS: Final[dict[str, WhisperModelInfo]] = {
    "whisper_tiny": WhisperModelInfo(
        name="whisper_tiny",
        display_name="Whisper Tiny（推荐，轻量）",
        encoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-tiny/tiny-encoder.onnx",
        decoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-tiny/tiny-decoder.onnx",
        config_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-tiny/tiny-tokens.txt",
        size_mb=75,
        quality="基础质量",
        performance="极速 | 内存占用 ~390MB",
        encoder_filename="tiny-encoder.onnx",
        decoder_filename="tiny-decoder.onnx",
        config_filename="tiny-tokens.txt",
        language_support="99种语言（中文、英文等）",
        version="tiny",
        precision="fp32"
    ),
    "whisper_base": WhisperModelInfo(
        name="whisper_base",
        display_name="Whisper Base（平衡推荐）",
        encoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-base/base-encoder.onnx",
        decoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-base/base-decoder.onnx",
        config_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-base/base-tokens.txt",
        size_mb=145,
        quality="良好质量",
        performance="快速 | 内存占用 ~500MB",
        encoder_filename="base-encoder.onnx",
        decoder_filename="base-decoder.onnx",
        config_filename="base-tokens.txt",
        language_support="99种语言（中文、英文等）",
        version="base",
        precision="fp32"
    ),
    "whisper_small": WhisperModelInfo(
        name="whisper_small",
        display_name="Whisper Small（高质量）",
        encoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-small/small-encoder.onnx",
        decoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-small/small-decoder.onnx",
        config_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-small/small-tokens.txt",
        size_mb=466,
        quality="优秀质量",
        performance="中速 | 内存占用 ~1.5GB",
        encoder_filename="small-encoder.onnx",
        decoder_filename="small-decoder.onnx",
        config_filename="small-tokens.txt",
        language_support="99种语言（中文、英文等）",
        version="small",
        precision="fp32"
    ),
    "whisper_medium": WhisperModelInfo(
        name="whisper_medium",
        display_name="Whisper Medium（专业质量）",
        encoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-medium/medium-encoder.onnx",
        decoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-medium/medium-decoder.onnx",
        config_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-medium/medium-tokens.txt",
        size_mb=1464,
        quality="顶级质量",
        performance="较慢 | 内存占用 ~3GB",
        encoder_filename="medium-encoder.onnx",
        decoder_filename="medium-decoder.onnx",
        config_filename="medium-tokens.txt",
        language_support="99种语言（中文、英文等）",
        version="medium",
        precision="fp32"
    ),
    "whisper_large_v3": WhisperModelInfo(
        name="whisper_large_v3",
        display_name="Whisper Large V3",
        encoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-large-v3/large-v3-encoder.onnx",
        decoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-large-v3/large-v3-decoder.onnx",
        config_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-large-v3/tokens.txt",
        size_mb=6800,
        quality="最高质量",
        performance="很慢 | 内存占用 ~10GB",
        encoder_filename="large-v3-encoder.onnx",
        decoder_filename="large-v3-decoder.onnx",
        config_filename="tokens.txt",
        language_support="99种语言（中文、英文等）",
        version="large-v3",
        precision="fp32",
        encoder_weights_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-large-v3/large-v3-encoder.weights",
        decoder_weights_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-large-v3/large-v3-decoder.weights",
        encoder_weights_filename="large-v3-encoder.weights",
        decoder_weights_filename="large-v3-decoder.weights"
    ),
    "whisper_large_v3_int8": WhisperModelInfo(
        name="whisper_large_v3_int8",
        display_name="Whisper Large V3 INT8（量化）",
        encoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-large-v3/large-v3-encoder.int8.onnx",
        decoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-large-v3/large-v3-decoder.int8.onnx",
        config_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sherpa-onnx-whisper-large-v3/tokens.txt",
        size_mb=1777,
        quality="极高质量",
        performance="较慢 | 内存占用 ~3GB",
        encoder_filename="large-v3-encoder.int8.onnx",
        decoder_filename="large-v3-decoder.int8.onnx",
        config_filename="tokens.txt",
        language_support="99种语言（中文、英文等）",
        version="large-v3",
        precision="int8"
    ),
}

# 默认 Whisper 模型（推荐使用 Tiny，轻量且支持多语言）
DEFAULT_WHISPER_MODEL_KEY: Final[str] = "whisper_tiny"


# SenseVoice/Paraformer 语音识别模型
# 使用 sherpa-onnx 推理引擎，无音频长度限制，速度更快
# 官方模型下载: https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models
# 注意：仅支持离线（Offline）模型，流式（Streaming）模型暂不支持
SENSEVOICE_MODELS: Final[dict[str, SenseVoiceModelInfo]] = {
    "sensevoice_zh_en_ja_ko_yue": SenseVoiceModelInfo(
        name="sensevoice_zh_en_ja_ko_yue",
        display_name="SenseVoice 多语言 FP32（高精度）",
        model_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sensevoice_zh_en_ja_ko_yue/model.onnx",
        tokens_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sensevoice_zh_en_ja_ko_yue/tokens.txt",
        size_mb=940,
        quality="极高质量",
        performance="极速 | 内存占用 ~1GB | 无长度限制",
        model_filename="model.onnx",  # FP32 完整版（需要新版 onnxruntime 支持 opset 17）
        tokens_filename="tokens.txt",
        language_support="中文、英文、等五十多种语言和方言",
        version="2024-07-17",
        model_type="sensevoice"
    ),
    "sensevoice_zh_en_ja_ko_yue_int8": SenseVoiceModelInfo(
        name="sensevoice_zh_en_ja_ko_yue_int8",
        display_name="SenseVoice 多语言 INT8（推荐，兼容）",
        model_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sensevoice_zh_en_ja_ko_yue/model.int8.onnx",
        tokens_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/sensevoice_zh_en_ja_ko_yue/tokens.txt",
        size_mb=240,
        quality="极高质量",
        performance="极速 | 内存占用 ~500MB | 无长度限制 | 兼容性好",
        model_filename="model.int8.onnx",  # INT8 量化版（兼容 opset 10，适合标准 onnxruntime）
        tokens_filename="tokens.txt",
        language_support="中文、英文、等五十多种语言和方言",
        version="2024-07-17",
        model_type="sensevoice"
    ),
    "paraformer_zh_small": SenseVoiceModelInfo(
        name="paraformer_zh_small",
        display_name="Paraformer 中文 INT8（轻量）",
        model_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer_zh_small/model.int8.onnx",
        tokens_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer_zh_small/tokens.txt",
        size_mb=200,
        quality="优秀质量",
        performance="极速 | 内存占用 ~300MB | 无长度限制",
        model_filename="model.int8.onnx",
        tokens_filename="tokens.txt",
        language_support="中文",
        version="2024-03-09",
        model_type="paraformer"
    ),
    "paraformer_zh_cantonese_en": SenseVoiceModelInfo(
        name="paraformer_zh_cantonese_en",
        display_name="Paraformer 中粤英 FP32（高精度）",
        model_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer-zh-cantonese-en/model.onnx",
        tokens_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer-zh-cantonese-en/tokens.txt",
        size_mb=830,
        quality="极高质量",
        performance="快速 | 内存占用 ~1GB | 无长度限制",
        model_filename="model.onnx",
        tokens_filename="tokens.txt",
        language_support="中文、粤语、英文",
        version="2024-03-09",
        model_type="paraformer"
    ),
    "paraformer_zh_cantonese_en_int8": SenseVoiceModelInfo(
        name="paraformer_zh_cantonese_en_int8",
        display_name="Paraformer 中粤英 INT8（推荐）",
        model_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer-zh-cantonese-en/model.int8.onnx",
        tokens_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer-zh-cantonese-en/tokens.txt",
        size_mb=233,
        quality="极高质量",
        performance="极速 | 内存占用 ~400MB | 无长度限制",
        model_filename="model.int8.onnx",
        tokens_filename="tokens.txt",
        language_support="中文、粤语、英文",
        version="2024-03-09",
        model_type="paraformer"
    ),
    "paraformer_zh": SenseVoiceModelInfo(
        name="paraformer_zh",
        display_name="Paraformer 中文 FP32（高精度）",
        model_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer-zh-2024-03-09/model.onnx",
        tokens_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer-zh-2024-03-09/tokens.txt",
        size_mb=784,
        quality="极高质量",
        performance="快速 | 内存占用 ~1GB | 无长度限制",
        model_filename="model.onnx",
        tokens_filename="tokens.txt",
        language_support="中文",
        version="2024-03-09",
        model_type="paraformer"
    ),
    "paraformer_zh_int8": SenseVoiceModelInfo(
        name="paraformer_zh_int8",
        display_name="Paraformer 中文 INT8",
        model_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer-zh-2024-03-09/model.int8.onnx",
        tokens_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/paraformer-zh-2024-03-09/tokens.txt",
        size_mb=216,
        quality="极高质量",
        performance="极速 | 内存占用 ~400MB | 无长度限制",
        model_filename="model.int8.onnx",
        tokens_filename="tokens.txt",
        language_support="中文",
        version="2024-03-09",
        model_type="paraformer"
    ),
}

# 默认 SenseVoice 模型（推荐使用 INT8 版本，兼容性好）
DEFAULT_SENSEVOICE_MODEL_KEY: Final[str] = "sensevoice_zh_en_ja_ko_yue_int8"


# OCR 模型配置（PaddleOCR v5）
@dataclass
class OCRModelInfo:
    """OCR 模型信息数据类。
    
    Attributes:
        name: 模型名称
        display_name: 显示名称
        det_url: 检测模型下载链接
        rec_url: 识别模型下载链接
        dict_url: 字典文件下载链接
        cls_url: 方向分类模型下载链接（可选）
        size_mb: 总文件大小(MB)
        quality: 质量描述
        performance: 性能描述
        det_filename: 检测模型文件名
        rec_filename: 识别模型文件名
        dict_filename: 字典文件名
        cls_filename: 方向分类模型文件名（可选）
        language_support: 支持的语言
        version: 版本号
        use_angle_cls: 是否使用方向分类
    """
    name: str
    display_name: str
    det_url: str
    rec_url: str
    dict_url: str
    cls_url: str
    size_mb: int
    quality: str
    performance: str
    det_filename: str
    rec_filename: str
    dict_filename: str
    cls_filename: str
    language_support: str = "中文、英文、数字、符号"
    version: str = "v5"
    use_angle_cls: bool = True


OCR_MODELS: Final[dict[str, OCRModelInfo]] = {
    "ppocr_v5": OCRModelInfo(
        name="ppocr_v5",
        display_name="PaddleOCR v5",
        det_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/PPOCR-v5/PP-OCRv5_server_det.onnx",
        rec_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/PPOCR-v5/PP-OCRv5_server_rec.onnx",
        dict_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/PPOCR-v5/PP-OCRv5_server_dict.txt",
        cls_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/PPOCR-v5/PP-OCRv5_server_cls.onnx",
        size_mb=171,
        quality="高精度",
        performance="支持简体中文、繁体中文、英文、日文",
        det_filename="PP-OCRv5_server_det.onnx",
        rec_filename="PP-OCRv5_server_rec.onnx",
        dict_filename="PP-OCRv5_server_dict.txt",
        cls_filename="PP-OCRv5_server_cls.onnx",
        language_support="中文、英文、数字、标点符号",
        version="v5",
        use_angle_cls=True
    ),
}

# 默认 OCR 模型
DEFAULT_OCR_MODEL_KEY: Final[str] = "ppocr_v5"



# 人脸检测模型配置（用于证件照等场景）
@dataclass
class FaceDetectionModelInfo:
    """人脸检测模型信息数据类。
    
    Attributes:
        name: 模型名称
        display_name: 显示名称
        url: 模型下载链接
        size_mb: 文件大小(MB)
        quality: 质量描述
        performance: 性能描述
        filename: 模型文件名
        version: 版本号
        input_size: 输入尺寸 (height, width)
        num_landmarks: 关键点数量
    """
    name: str
    display_name: str
    url: str
    size_mb: int
    quality: str
    performance: str
    filename: str
    version: str = "1.0"
    input_size: tuple = (640, 640)
    num_landmarks: int = 5  # 5个关键点：左眼、右眼、鼻子、左嘴角、右嘴角


FACE_DETECTION_MODELS: Final[dict[str, FaceDetectionModelInfo]] = {
    "retinaface_resnet50": FaceDetectionModelInfo(
        name="retinaface_resnet50",
        display_name="RetinaFace ResNet50（推荐）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/retinaface/retinaface-resnet50.onnx",
        size_mb=105,
        quality="极高精度 | WiderFace Hard 91.4%",
        performance="速度适中 | 适合证件照场景",
        filename="retinaface-resnet50.onnx",
        version="1.0",
        input_size=(640, 640),
        num_landmarks=5
    ),
}

# 默认人脸检测模型
DEFAULT_FACE_DETECTION_MODEL_KEY: Final[str] = "retinaface_resnet50"


# 字幕/水印移除模型配置
@dataclass
class SubtitleRemoveModelInfo:
    """字幕/水印移除模型信息数据类。
    
    Attributes:
        name: 模型名称
        display_name: 显示名称
        encoder_url: encoder模型下载链接
        infer_url: infer模型下载链接
        decoder_url: decoder模型下载链接
        size_mb: 文件大小(MB)
        quality: 质量描述
        performance: 性能描述
        encoder_filename: encoder文件名
        infer_filename: infer文件名
        decoder_filename: decoder文件名
        version: 版本号
        neighbor_stride: 相邻帧步长
        ref_length: 参考帧长度
    """
    name: str
    display_name: str
    encoder_url: str
    infer_url: str
    decoder_url: str
    size_mb: int
    quality: str
    performance: str
    encoder_filename: str
    infer_filename: str
    decoder_filename: str
    version: str = "1.0"
    neighbor_stride: int = 5
    ref_length: int = 10


SUBTITLE_REMOVE_MODELS: Final[dict[str, SubtitleRemoveModelInfo]] = {
    "sttn_v1": SubtitleRemoveModelInfo(
        name="sttn_v1",
        display_name="STTN 视频修复模型",
        encoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/subtitle-remove/sttn/infer_model_encoder.onnx",
        infer_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/subtitle-remove/sttn/infer_model_infer.onnx",
        decoder_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/subtitle-remove/sttn/infer_model_decoder.onnx",
        size_mb=66,  # 1.63 + 63.28 + 1.63 ≈ 66.54
        quality="高质量视频修复 | 时空注意力机制",
        performance="GPU加速推荐 | 适合去字幕/水印",
        encoder_filename="infer_model_encoder.onnx",
        infer_filename="infer_model_infer.onnx",
        decoder_filename="infer_model_decoder.onnx",
        version="1.0",
        neighbor_stride=5,
        ref_length=10
    ),
}

# 默认字幕移除模型
DEFAULT_SUBTITLE_REMOVE_MODEL_KEY: Final[str] = "sttn_v1"


# VAD（语音活动检测）模型配置
@dataclass
class VADModelInfo:
    """VAD 模型信息数据类。
    
    Attributes:
        name: 模型名称
        display_name: 显示名称
        url: 模型下载链接
        size_mb: 文件大小(MB)
        quality: 质量描述
        performance: 性能描述
        filename: 模型文件名
        version: 版本号
        sample_rate: 采样率
        threshold: 语音检测阈值（0-1，默认0.5）
        min_silence_duration: 最小静音时长（秒）
        min_speech_duration: 最小语音时长（秒）
        window_size: 窗口大小（毫秒）
    """
    name: str
    display_name: str
    url: str
    size_mb: int
    quality: str
    performance: str
    filename: str
    version: str = "5"
    sample_rate: int = 16000
    threshold: float = 0.5
    min_silence_duration: float = 0.5
    min_speech_duration: float = 0.25
    window_size: int = 512  # 32ms at 16kHz


VAD_MODELS: Final[dict[str, VADModelInfo]] = {
    "silero_vad_v5": VADModelInfo(
        name="silero_vad_v5",
        display_name="Silero VAD v5（推荐）",
        url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/vad/silero_vad_v5.onnx",
        size_mb=2,
        quality="高精度语音检测",
        performance="极速 | 内存占用 ~50MB | 支持实时处理",
        filename="silero_vad_v5.onnx",
        version="5",
        sample_rate=16000,
        threshold=0.5,
        min_silence_duration=0.5,
        min_speech_duration=0.25,
        window_size=512
    ),
}

# 默认 VAD 模型
DEFAULT_VAD_MODEL_KEY: Final[str] = "silero_vad_v5"


# 标点恢复模型配置
@dataclass
class PunctuationModelInfo:
    """标点恢复模型信息数据类。
    
    Attributes:
        name: 模型名称
        display_name: 显示名称
        model_url: 模型文件下载链接
        tokens_url: tokens 文件下载链接
        size_mb: 文件大小(MB)
        quality: 质量描述
        performance: 性能描述
        model_filename: 模型文件名
        tokens_filename: tokens 文件名
        language_support: 支持的语言
        version: 版本号
        model_type: 模型类型（offline/online）
    """
    name: str
    display_name: str
    model_url: str
    tokens_url: str
    size_mb: int
    quality: str
    performance: str
    model_filename: str
    tokens_filename: str
    language_support: str
    version: str = "2024-04-12"
    model_type: str = "offline"


PUNCTUATION_MODELS: Final[dict[str, PunctuationModelInfo]] = {
    "ct_transformer_zh_en_int8": PunctuationModelInfo(
        name="ct_transformer_zh_en_int8",
        display_name="CT-Transformer 中英文 INT8（推荐）",
        model_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/CT-Transformer/model.int8.onnx",
        tokens_url="https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/whisper/CT-Transformer/tokens.json",
        size_mb=100,
        quality="高精度标点恢复",
        performance="快速 | 内存占用 ~200MB | 支持中英文混合",
        model_filename="model.onnx",  # sherpa-onnx 期望的文件名
        tokens_filename="tokens.json",
        language_support="中文、英文",
        version="2024-04-12",
        model_type="offline"
    ),
}

# 默认标点恢复模型
DEFAULT_PUNCTUATION_MODEL_KEY: Final[str] = "ct_transformer_zh_en_int8"


# TTS（文字转语音）模型配置
@dataclass
class TTSModelInfo:
    """TTS 模型信息数据类。
    
    Attributes:
        name: 模型名称
        display_name: 显示名称
        model_url: 模型文件下载链接
        tokens_url: tokens 文件下载链接
        size_mb: 文件大小(MB)
        quality: 质量描述
        performance: 性能描述
        model_filename: 模型文件名
        tokens_filename: tokens 文件名
        language_support: 支持的语言
        num_speakers: 说话人数量
        model_type: 模型架构类型（vits/kokoro/matcha）
        lexicon_url: 词典文件下载链接（部分 VITS 模型需要）
        lexicon_filename: 词典文件名
        data_dir_url: espeak-ng 数据目录下载链接（压缩包，部分 Piper 模型需要）
        data_dir_name: espeak-ng 数据目录名
        rule_fsts_url: 文本规范化 FST 文件下载链接
        rule_fsts_filename: FST 文件名
        vocoder_url: vocoder 模型下载链接（Matcha 架构需要）
        vocoder_filename: vocoder 模型文件名
        voices_url: 说话人音色文件下载链接（Kokoro 架构需要）
        voices_filename: 说话人音色文件名
        dict_dir_url: 词典目录下载链接（Kokoro 架构需要）
        dict_dir_name: 词典目录名
    """
    name: str
    display_name: str
    model_url: str
    tokens_url: str
    size_mb: int
    quality: str
    performance: str
    model_filename: str = "model.onnx"
    tokens_filename: str = "tokens.txt"
    language_support: str = "中文"
    num_speakers: int = 1
    model_type: str = "vits"
    lexicon_url: str = ""
    lexicon_filename: str = ""
    data_dir_url: str = ""
    data_dir_name: str = ""
    rule_fsts_url: str = ""
    rule_fsts_filename: str = ""
    vocoder_url: str = ""
    vocoder_filename: str = ""
    voices_url: str = ""
    voices_filename: str = ""
    dict_dir_url: str = ""
    dict_dir_name: str = ""
    rule_fars_url: str = ""
    rule_fars_filename: str = ""
    speaker_names: dict = None


# Kokoro v1.0 speaker name mapping (53 speakers)
KOKORO_SPEAKER_NAMES: Final[dict[int, str]] = {
    0: "af_alloy", 1: "af_aoede", 2: "af_bella", 3: "af_heart", 4: "af_jessica",
    5: "af_kore", 6: "af_nicole", 7: "af_nova", 8: "af_river", 9: "af_sarah",
    10: "af_sky", 11: "am_adam", 12: "am_echo", 13: "am_eric", 14: "am_fenrir",
    15: "am_liam", 16: "am_michael", 17: "am_onyx", 18: "am_puck", 19: "am_santa",
    20: "bf_alice", 21: "bf_emma", 22: "bf_isabella", 23: "bf_lily", 24: "bm_daniel",
    25: "bm_fable", 26: "bm_george", 27: "bm_lewis", 28: "ef_dora", 29: "em_alex",
    30: "ff_siwis", 31: "hf_alpha", 32: "hf_beta", 33: "hm_omega", 34: "hm_psi",
    35: "if_sara", 36: "im_nicola", 37: "jf_alpha", 38: "jf_gongitsune",
    39: "jf_nezumi", 40: "jf_tebukuro", 41: "jm_kumo",
    42: "pf_dora", 43: "pm_alex", 44: "pm_santa", 45: "zf_xiaobei", 46: "zf_xiaoni",
    47: "zf_xiaoxiao", 48: "zf_xiaoyi", 49: "zm_yunjian", 50: "zm_yunxi",
    51: "zm_yunxia", 52: "zm_yunyang",
}


_TTS_BASE = "https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/tts"

TTS_MODELS: Final[dict[str, TTSModelInfo]] = {
    "melo_tts_zh_en": TTSModelInfo(
        name="melo_tts_zh_en",
        display_name="MeloTTS 中英文（推荐）",
        model_url=f"{_TTS_BASE}/vits-melo-tts-zh_en/model.onnx",
        tokens_url=f"{_TTS_BASE}/vits-melo-tts-zh_en/tokens.txt",
        size_mb=170,
        quality="高质量中英文混合语音",
        performance="快速 | 内存占用 ~300MB",
        model_filename="model.onnx",
        tokens_filename="tokens.txt",
        language_support="中文、英文",
        num_speakers=1,
        model_type="vits",
        lexicon_url=f"{_TTS_BASE}/vits-melo-tts-zh_en/lexicon.txt",
        lexicon_filename="lexicon.txt",
        dict_dir_url=f"{_TTS_BASE}/vits-melo-tts-zh_en/dict.tar.gz",
        dict_dir_name="dict",
        rule_fsts_url=f"{_TTS_BASE}/vits-melo-tts-zh_en/phone.fst,{_TTS_BASE}/vits-melo-tts-zh_en/date.fst,{_TTS_BASE}/vits-melo-tts-zh_en/number.fst",
        rule_fsts_filename="phone.fst,date.fst,number.fst",
    ),
    "piper_zh_huayan": TTSModelInfo(
        name="piper_zh_huayan",
        display_name="Piper 中文花妍（轻量）",
        model_url=f"{_TTS_BASE}/piper-zh_CN-huayan-medium/zh_CN-huayan-medium.onnx",
        tokens_url=f"{_TTS_BASE}/piper-zh_CN-huayan-medium/tokens.txt",
        size_mb=65,
        quality="中文女声，自然流畅",
        performance="极速 | 内存占用 ~150MB",
        model_filename="zh_CN-huayan-medium.onnx",
        tokens_filename="tokens.txt",
        language_support="中文",
        num_speakers=1,
        model_type="vits",
        data_dir_url=f"{_TTS_BASE}/piper-zh_CN-huayan-medium/espeak-ng-data.tar.gz",
        data_dir_name="espeak-ng-data",
    ),
    "vits_zh_fanchen": TTSModelInfo(
        name="vits_zh_fanchen",
        display_name="VITS 中文多人（187说话人）",
        model_url=f"{_TTS_BASE}/vits-zh-hf-fanchen-C/vits-zh-hf-fanchen-C.onnx",
        tokens_url=f"{_TTS_BASE}/vits-zh-hf-fanchen-C/tokens.txt",
        size_mb=120,
        quality="多角色中文语音，187种音色可选",
        performance="中速 | 内存占用 ~500MB",
        model_filename="vits-zh-hf-fanchen-C.onnx",
        tokens_filename="tokens.txt",
        language_support="中文",
        num_speakers=187,
        model_type="vits",
        lexicon_url=f"{_TTS_BASE}/vits-zh-hf-fanchen-C/lexicon.txt",
        lexicon_filename="lexicon.txt",
        dict_dir_url=f"{_TTS_BASE}/vits-zh-hf-fanchen-C/dict.tar.gz",
        dict_dir_name="dict",
        rule_fsts_url=f"{_TTS_BASE}/vits-zh-hf-fanchen-C/phone.fst,{_TTS_BASE}/vits-zh-hf-fanchen-C/date.fst,{_TTS_BASE}/vits-zh-hf-fanchen-C/number.fst",
        rule_fsts_filename="phone.fst,date.fst,number.fst",
    ),
    "vits_zh_aishell3": TTSModelInfo(
        name="vits_zh_aishell3",
        display_name="VITS aishell3（174说话人）",
        model_url=f"{_TTS_BASE}/vits-icefall-zh-aishell3/model.onnx",
        tokens_url=f"{_TTS_BASE}/vits-icefall-zh-aishell3/tokens.txt",
        size_mb=210,
        quality="专业中文多人语音，174种音色",
        performance="中速 | 内存占用 ~800MB",
        model_filename="model.onnx",
        tokens_filename="tokens.txt",
        language_support="中文",
        num_speakers=174,
        model_type="vits",
        lexicon_url=f"{_TTS_BASE}/vits-icefall-zh-aishell3/lexicon.txt",
        lexicon_filename="lexicon.txt",
        rule_fsts_url=f"{_TTS_BASE}/vits-icefall-zh-aishell3/phone.fst,{_TTS_BASE}/vits-icefall-zh-aishell3/date.fst,{_TTS_BASE}/vits-icefall-zh-aishell3/number.fst",
        rule_fsts_filename="phone.fst,date.fst,number.fst",
        rule_fars_url=f"{_TTS_BASE}/vits-icefall-zh-aishell3/rule.far",
        rule_fars_filename="rule.far",
    ),
    "kokoro_multi": TTSModelInfo(
        name="kokoro_multi",
        display_name="Kokoro 多语言（高音质）",
        model_url=f"{_TTS_BASE}/kokoro-multi/model.onnx",
        tokens_url=f"{_TTS_BASE}/kokoro-multi/tokens.txt",
        size_mb=350,
        quality="高音质多语言，53种音色",
        performance="中速 | 内存占用 ~600MB",
        model_filename="model.onnx",
        tokens_filename="tokens.txt",
        language_support="中文、英文、日文、韩文、法文等",
        num_speakers=53,
        model_type="kokoro",
        speaker_names=KOKORO_SPEAKER_NAMES,
        lexicon_url=f"{_TTS_BASE}/kokoro-multi/lexicon-us-en.txt,{_TTS_BASE}/kokoro-multi/lexicon-zh.txt",
        lexicon_filename="lexicon-us-en.txt,lexicon-zh.txt",
        voices_url=f"{_TTS_BASE}/kokoro-multi/voices.bin",
        voices_filename="voices.bin",
        data_dir_url=f"{_TTS_BASE}/kokoro-multi/espeak-ng-data.tar.gz",
        data_dir_name="espeak-ng-data",
        dict_dir_url=f"{_TTS_BASE}/kokoro-multi/dict.tar.gz",
        dict_dir_name="dict",
        rule_fsts_url=f"{_TTS_BASE}/kokoro-multi/phone-zh.fst,{_TTS_BASE}/kokoro-multi/date-zh.fst,{_TTS_BASE}/kokoro-multi/number-zh.fst",
        rule_fsts_filename="phone-zh.fst,date-zh.fst,number-zh.fst",
    ),
    "matcha_zh_baker": TTSModelInfo(
        name="matcha_zh_baker",
        display_name="Matcha 中文 Baker",
        model_url=f"{_TTS_BASE}/matcha-icefall-zh-baker/model-steps-3.onnx",
        tokens_url=f"{_TTS_BASE}/matcha-icefall-zh-baker/tokens.txt",
        size_mb=130,
        quality="高质量中文语音，配合 Vocos vocoder",
        performance="较快 | 内存占用 ~400MB",
        model_filename="model-steps-3.onnx",
        tokens_filename="tokens.txt",
        language_support="中文",
        num_speakers=1,
        model_type="matcha",
        lexicon_url=f"{_TTS_BASE}/matcha-icefall-zh-baker/lexicon.txt",
        lexicon_filename="lexicon.txt",
        vocoder_url=f"{_TTS_BASE}/matcha-icefall-zh-baker/vocos-22khz-univ.onnx",
        vocoder_filename="vocos-22khz-univ.onnx",
        dict_dir_url=f"{_TTS_BASE}/matcha-icefall-zh-baker/dict.tar.gz",
        dict_dir_name="dict",
        rule_fsts_url=f"{_TTS_BASE}/matcha-icefall-zh-baker/phone.fst,{_TTS_BASE}/matcha-icefall-zh-baker/date.fst,{_TTS_BASE}/matcha-icefall-zh-baker/number.fst",
        rule_fsts_filename="phone.fst,date.fst,number.fst",
    ),
}

DEFAULT_TTS_MODEL_KEY: Final[str] = "melo_tts_zh_en"


@dataclass
class DepthModelInfo:
    """Depth Anything V2 ONNX 模型。"""

    name: str
    display_name: str
    url: str
    fallback_url: str
    size_mb: int
    quality: str
    performance: str
    filename: str
    version: str = "v2"
    license: str = "Apache-2.0"


_MS_DEPTH = (
    "https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/"
    "models/depth_anything/v2"
)
_GH_DEPTH = "https://github.com/fabio-sim/Depth-Anything-ONNX/releases/download/v2.0.0"

DEPTH_MODELS: Final[dict[str, DepthModelInfo]] = {
    "dav2_vits": DepthModelInfo(
        name="dav2_vits",
        display_name="Depth Anything V2 Small（相对深度）",
        url=f"{_MS_DEPTH}/depth_anything_v2_vits_dynamic.onnx",
        fallback_url=f"{_GH_DEPTH}/depth_anything_v2_vits_dynamic.onnx",
        size_mb=95,
        quality="相对深度，通用场景",
        performance="约 95MB，速度较快",
        filename="depth_anything_v2_vits_dynamic.onnx",
    ),
    "dav2_vits_indoor": DepthModelInfo(
        name="dav2_vits_indoor",
        display_name="Depth Anything V2 Small（室内米制）",
        url=f"{_MS_DEPTH}/depth_anything_v2_vits_indoor_dynamic.onnx",
        fallback_url=f"{_GH_DEPTH}/depth_anything_v2_vits_indoor_dynamic.onnx",
        size_mb=95,
        quality="室内米制深度，最远约 20 米",
        performance="约 95MB，速度较快",
        filename="depth_anything_v2_vits_indoor_dynamic.onnx",
    ),
    "dav2_vits_outdoor": DepthModelInfo(
        name="dav2_vits_outdoor",
        display_name="Depth Anything V2 Small（室外米制）",
        url=f"{_MS_DEPTH}/depth_anything_v2_vits_outdoor_dynamic.onnx",
        fallback_url=f"{_GH_DEPTH}/depth_anything_v2_vits_outdoor_dynamic.onnx",
        size_mb=95,
        quality="室外米制深度，最远约 80 米",
        performance="约 95MB，速度较快",
        filename="depth_anything_v2_vits_outdoor_dynamic.onnx",
    ),
}

DEFAULT_DEPTH_MODEL_KEY: Final[str] = "dav2_vits"


@dataclass
class FaceSwapModelInfo:
    """AI 换脸与五官修复 ONNX 模型套件信息。"""

    name: str
    display_name: str
    det_url: str
    rec_url: str
    swap_url: str
    size_mb: int
    quality: str
    performance: str
    det_filename: str
    rec_filename: str
    swap_filename: str
    det_fallback_url: str = ""
    rec_fallback_url: str = ""
    swap_fallback_url: str = ""
    enhance_url: str = ""
    enhance_filename: str = ""
    enhance_fallback_url: str = ""
    version: str = "1.0"


_MS_FACESWAP = (
    "https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/"
    "models/face_swap"
)
_HF_MIRROR_BUFFALO = "https://hf-mirror.com/public-data/insightface/resolve/main/models/buffalo_l"
_HF_ORIGIN_BUFFALO = "https://huggingface.co/public-data/insightface/resolve/main/models/buffalo_l"
_HF_MIRROR_DLC = "https://hf-mirror.com/hacksider/deep-live-cam/resolve/main"
_HF_ORIGIN_DLC = "https://huggingface.co/hacksider/deep-live-cam/resolve/main"
_HF_MIRROR_INSWAPPER32 = "https://hf-mirror.com/ezioruan/inswapper_128.onnx/resolve/main"
_HF_ORIGIN_INSWAPPER32 = "https://huggingface.co/ezioruan/inswapper_128.onnx/resolve/main"

FACE_SWAP_MODELS: Final[dict[str, FaceSwapModelInfo]] = {
    "inswapper_128_fp16": FaceSwapModelInfo(
        name="inswapper_128_fp16",
        display_name="InSwapper 128 FP16 极速套件（推荐）",
        det_url=f"{_MS_FACESWAP}/det_10g.onnx",
        det_fallback_url=f"{_HF_MIRROR_BUFFALO}/det_10g.onnx|{_HF_ORIGIN_BUFFALO}/det_10g.onnx",
        rec_url=f"{_MS_FACESWAP}/w600k_r50.onnx",
        rec_fallback_url=f"{_HF_MIRROR_BUFFALO}/w600k_r50.onnx|{_HF_ORIGIN_BUFFALO}/w600k_r50.onnx",
        swap_url=f"{_MS_FACESWAP}/inswapper_128_fp16.onnx",
        swap_fallback_url=f"{_HF_MIRROR_DLC}/inswapper_128_fp16.onnx|{_HF_ORIGIN_DLC}/inswapper_128_fp16.onnx",
        size_mb=447,
        quality="自然融合 · 肤色自适应与口型保留",
        performance="极速 | 适合图片、长视频与摄像头实时换脸",
        det_filename="det_10g.onnx",
        rec_filename="w600k_r50.onnx",
        swap_filename="inswapper_128_fp16.onnx",
    ),
    "inswapper_128_gfpgan": FaceSwapModelInfo(
        name="inswapper_128_gfpgan",
        display_name="InSwapper 128 + GFPGAN v1.4 高清五官修复套件",
        det_url=f"{_MS_FACESWAP}/det_10g.onnx",
        det_fallback_url=f"{_HF_MIRROR_BUFFALO}/det_10g.onnx|{_HF_ORIGIN_BUFFALO}/det_10g.onnx",
        rec_url=f"{_MS_FACESWAP}/w600k_r50.onnx",
        rec_fallback_url=f"{_HF_MIRROR_BUFFALO}/w600k_r50.onnx|{_HF_ORIGIN_BUFFALO}/w600k_r50.onnx",
        swap_url=f"{_MS_FACESWAP}/inswapper_128_fp16.onnx",
        swap_fallback_url=f"{_HF_MIRROR_DLC}/inswapper_128_fp16.onnx|{_HF_ORIGIN_DLC}/inswapper_128_fp16.onnx",
        enhance_url=f"{_MS_FACESWAP}/GFPGANv1.4.onnx",
        enhance_fallback_url=f"{_HF_MIRROR_DLC}/GFPGANv1.4.onnx|{_HF_ORIGIN_DLC}/GFPGANv1.4.onnx",
        size_mb=772,
        quality="512×512 高清五官与皮肤纹理超分重建",
        performance="高清 | 共享极速底模，适合大图特写与精修视频",
        det_filename="det_10g.onnx",
        rec_filename="w600k_r50.onnx",
        swap_filename="inswapper_128_fp16.onnx",
        enhance_filename="GFPGANv1.4.onnx",
    ),
    "inswapper_128_fp32": FaceSwapModelInfo(
        name="inswapper_128_fp32",
        display_name="InSwapper 128 FP32 标准全精度套件",
        det_url=f"{_MS_FACESWAP}/det_10g.onnx",
        det_fallback_url=f"{_HF_MIRROR_BUFFALO}/det_10g.onnx|{_HF_ORIGIN_BUFFALO}/det_10g.onnx",
        rec_url=f"{_MS_FACESWAP}/w600k_r50.onnx",
        rec_fallback_url=f"{_HF_MIRROR_BUFFALO}/w600k_r50.onnx|{_HF_ORIGIN_BUFFALO}/w600k_r50.onnx",
        swap_url=f"{_MS_FACESWAP}/inswapper_128.onnx",
        swap_fallback_url=f"{_HF_MIRROR_INSWAPPER32}/inswapper_128.onnx|{_HF_ORIGIN_INSWAPPER32}/inswapper_128.onnx",
        size_mb=711,
        quality="FP32 全精度权重 · 兼容早期设备",
        performance="稳健 | 适合不支持 FP16 加速的环境",
        det_filename="det_10g.onnx",
        rec_filename="w600k_r50.onnx",
        swap_filename="inswapper_128.onnx",
    ),
}

DEFAULT_FACE_SWAP_MODEL_KEY: Final[str] = "inswapper_128_fp16"
