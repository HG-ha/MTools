# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path
from typing import Literal

from mcp_server import image_ops
from mcp_server.helpers import (
    compress_mode,
    convert_subtitle_file,
    fail,
    ok,
    quality_value,
    resolve_input,
    resolve_output,
)
from mcp_server.media_ops import image_search_similar, make_image_enhancer, watermark_remove_ai
from mcp_server.handlers import register_handler
from mcp_server.runtime import get_config_service, get_image_service, get_output_dir
from services.image_service import ImageService


def register_handlers_only() -> None:
    register_handler("mtools_image", _mtools_image_impl())


def register(mcp) -> None:
    fn = _mtools_image_impl()
    register_handler("mtools_image", fn)
    mcp.tool()(fn)


def _mtools_image_impl():
    def mtools_image(
        action: Literal[
            "compress", "format", "resize", "crop", "rotate", "background", "watermark",
            "watermark_remove", "info", "exif", "qrcode", "to_base64", "gif", "enhance",
            "puzzle_merge", "puzzle_split", "search", "ocr", "color_space", "border", "depth",
            "face_blur", "qrcode_decode", "doc_scan", "app_icon", "screenshot_beautify", "dedup",
            "diff", "palette", "filter", "blind_watermark", "social_ascii",
            "subtitle_long", "sprite_sheet", "exif_gps", "wcag_wallpaper", "face_swap", "scroll_stitch",
        ],
        input_path: str = "",
        output_path: str = "",
        input_paths: str = "",
        text: str = "",
        quality: Literal["high", "medium", "low"] = "medium",
        compress_mode_name: Literal["fast", "balanced", "max"] = "balanced",
        target_format: str = "png",
        width: int = 0,
        height: int = 0,
        keep_aspect: bool = True,
        left: int = 0,
        top: int = 0,
        right: int = 0,
        bottom: int = 0,
        rotate_mode: Literal["rotate_90", "rotate_180", "rotate_270", "flip_horizontal", "flip_vertical", "custom"] = "rotate_90",
        angle: float = 0,
        model_key: str = "",
        watermark_position: str = "bottom_right",
        watermark_opacity: int = 128,
        font_size: int = 36,
        color: str = "#FFFFFF",
        qrcode_level: Literal["L", "M", "Q", "H"] = "M",
        color_space: str = "grayscale",
        binary_threshold: int = 128,
        border_top: int = 10,
        border_bottom: int = 10,
        border_left: int = 10,
        border_right: int = 10,
        corner_radius: int = 0,
        puzzle_rows: int = 3,
        puzzle_cols: int = 3,
        puzzle_spacing: int = 0,
        puzzle_shuffle: bool = False,
        puzzle_direction: Literal["horizontal", "vertical", "grid"] = "horizontal",
        grid_cols: int = 3,
        gif_speed: float = 1.0,
        gif_reverse: bool = False,
        denoise_strength: int = 0,
        sharpen_strength: int = 0,
        enhance_scale: float = 0,
        remove_mode: Literal["simple", "ai"] = "simple",
        grayscale: bool = True,
        blur_style: Literal["gaussian", "mosaic", "emoji", "solid"] = "gaussian",
        blur_strength: int = 25,
        boxes_json: str = "",
        auto_crop: bool = True,
        enhance_mode: Literal["shadow_remove", "bw_scan", "gray_clahe", "original"] = "shadow_remove",
        icon_targets: str = "ico,icns,png_pack",
        corner_radius_ratio: float = 0.18,
        padding_ratio: float = 0.05,
        gradient: str = "sunset",
        padding: int = 64,
        shadow_blur: int = 28,
        window_controls: bool = True,
        aspect_ratio: str = "auto",
        max_distance: int = 6,
        secondary_path: str = "",
        diff_mode: Literal["highlight", "heatmap", "side_by_side"] = "highlight",
        threshold: int = 15,
        num_colors: int = 6,
        filter_preset: str = "vintage",
        brightness: float = 1.0,
        contrast: float = 1.0,
        saturation: float = 1.0,
        blur_radius: float = 0.0,
        vignette: float = 0.0,
        wm_op: Literal["embed", "extract"] = "embed",
        strength: float = 28.0,
        social_op: Literal["social", "barcode", "ascii"] = "barcode",
        social_preset: str = "xiaohongshu_3_4",
        fit_mode: Literal["cover", "contain"] = "cover",
        symbology: Literal["code128", "code39"] = "code128",
        long_op: Literal["stitch", "slice"] = "stitch",
        subtitle_ratio: float = 0.18,
        slice_height: int = 1600,
        sprite_op: Literal["pack", "unpack"] = "pack",
        sprite_padding: int = 4,
        prefix: str = "",
        exif_op: Literal["extract_gps", "convert_coords", "shift_time"] = "extract_gps",
        offset_seconds: float = 0.0,
        author: str = "",
        lat: float = 39.9042,
        lon: float = 116.4074,
        from_crs: Literal["wgs84", "gcj02", "bd09"] = "wgs84",
        to_crs: Literal["wgs84", "gcj02", "bd09"] = "gcj02",
        wcag_op: Literal["wcag", "wallpaper"] = "wcag",
        bg_color: str = "#438EDB",
        wallpaper_style: Literal["mesh", "aurora", "lowpoly", "grain"] = "mesh",
        seed: int = 0,
    ) -> str:
        """图片处理全能力：压缩/格式/裁剪/旋转/水印/抠图/增强/OCR/拼图/搜图/GIF/边框等。"""
        try:
            cfg = get_config_service()
            svc = get_image_service()
            q = quality_value(quality)

            if action == "info":
                return ok({"info": svc.get_detailed_image_info(resolve_input(input_path))})
            if action == "to_base64":
                return ok(image_ops.image_to_base64(resolve_input(input_path)))
            if action == "qrcode":
                if not text.strip():
                    return fail("qrcode 需要 text 参数")
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "qrcode.png"
                out.parent.mkdir(parents=True, exist_ok=True)
                image_ops.generate_qrcode(text, out, level=qrcode_level)
                return ok({"output_path": str(out)})
            if action == "dedup":
                from services.image_extra_service import ImageExtraService
                raw_paths = [p.strip() for p in (input_paths or input_path).split(",") if p.strip()]
                if not raw_paths:
                    return fail("dedup 需要 input_paths（逗号分隔）")
                groups = ImageExtraService().find_similar_images([resolve_input(p) for p in raw_paths], max_distance=max_distance)
                return ok({"groups": groups, "group_count": len(groups)})

            src = resolve_input(input_path) if input_path.strip() else None
            _single_file_actions = {
                "compress", "format", "resize", "crop", "rotate",
                "watermark", "watermark_remove", "exif", "color_space",
                "border", "puzzle_split", "gif", "search", "background",
                "enhance", "depth", "ocr", "qrcode_decode", "doc_scan",
                "app_icon", "screenshot_beautify", "face_blur", "face_swap", "diff",
                "palette", "filter", "blind_watermark",
            }
            if action in _single_file_actions or (action == "social_ascii" and social_op != "barcode"):
                if src is None:
                    return fail(f"{action} 缺少必填参数 input_path（请传入真实本地图片路径）")
                if not src.is_file():
                    return fail(f"输入图片文件不存在: {src}")

            if action == "compress":
                out = resolve_output(src, output_path or None)
                success, message = svc.compress_image(src, out, mode=compress_mode(compress_mode_name), quality=q)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "format":
                ext = target_format if target_format.startswith(".") else f".{target_format}"
                out = resolve_output(src, output_path or None, suffix=ext)
                return ok({"output_path": str(out)}) if svc.convert_format(src, out, quality=q) else fail("格式转换失败")
            if action == "resize":
                out = resolve_output(src, output_path or None)
                if not svc.resize_image(src, out, width=width or None, height=height or None, keep_aspect=keep_aspect):
                    return fail("缩放失败")
                return ok({"output_path": str(out)})
            if action == "crop":
                out = resolve_output(src, output_path or None)
                image_ops.crop_image(src, out, left, top, right, bottom)
                return ok({"output_path": str(out)})
            if action == "rotate":
                out = resolve_output(src, output_path or None)
                image_ops.rotate_image(src, out, rotate_mode, angle, color)
                return ok({"output_path": str(out)})
            if action == "watermark":
                if not text.strip():
                    return fail("watermark 需要 text")
                out = resolve_output(src, output_path or None)
                image_ops.add_text_watermark(src, out, text, watermark_position, watermark_opacity, font_size, color)
                return ok({"output_path": str(out)})
            if action == "watermark_remove":
                out = resolve_output(src, output_path or None)
                if remove_mode == "ai":
                    watermark_remove_ai(
                        cfg, src, out, model_key or "sttn_v1",
                        left=left, top=top, right=right, bottom=bottom,
                    )
                else:
                    image_ops.remove_watermark_simple(src, out, left, top, right, bottom)
                return ok({"output_path": str(out)})
            if action == "exif":
                from PIL import Image
                out = resolve_output(src, output_path or None)
                with Image.open(src) as img:
                    clean = Image.new(img.mode, img.size)
                    clean.putdata(list(img.getdata()))
                    clean.save(out)
                return ok({"output_path": str(out)})
            if action == "color_space":
                out = resolve_output(src, output_path or None)
                image_ops.convert_color_space(src, out, color_space, binary_threshold)
                return ok({"output_path": str(out)})
            if action == "border":
                out = resolve_output(src, output_path or None)
                image_ops.add_border(src, out, border_top, border_bottom, border_left, border_right, color, corner_radius)
                return ok({"output_path": str(out)})
            if action == "puzzle_split":
                out = resolve_output(src, output_path or None, suffix=".png")
                image_ops.puzzle_split(src, out, puzzle_rows, puzzle_cols, puzzle_spacing, puzzle_shuffle)
                return ok({"output_path": str(out)})
            if action == "puzzle_merge":
                paths = [Path(p.strip()) for p in input_paths.split(",") if p.strip()]
                if not paths:
                    return fail("puzzle_merge 需要 input_paths（逗号分隔）")
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "puzzle_merged.png"
                image_ops.puzzle_merge(paths, out, puzzle_direction, puzzle_spacing, grid_cols)
                return ok({"output_path": str(out)})
            if action == "gif":
                from models.gif_adjustment import GifAdjustmentOptions
                out = resolve_output(src, output_path or None, suffix=".gif")
                opts = GifAdjustmentOptions(speed_factor=gif_speed, reverse_order=gif_reverse)
                success, message = svc.adjust_gif(src, out, opts)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "search":
                result = image_search_similar(cfg, src)
                return ok({"results": result})
            if action == "background":
                from constants.model_config import BACKGROUND_REMOVAL_MODELS
                from services.image_service import BackgroundRemover
                from PIL import Image
                key = model_key or cfg.get_config_value("background_model_key", "rmbg_1.4_quantized")
                model = BACKGROUND_REMOVAL_MODELS[key]
                mp = cfg.get_data_dir() / "models" / "background_removal" / model.version / model.filename
                remover = BackgroundRemover(mp, cfg)
                with Image.open(src) as img:
                    result = remover.remove_background(img)
                out = resolve_output(src, output_path or None, suffix=".png")
                result.save(out)
                remover.unload_model()
                return ok({"output_path": str(out)})
            if action == "enhance":
                from constants.model_config import DEFAULT_ENHANCE_MODEL_KEY, IMAGE_ENHANCE_MODELS
                from PIL import Image
                import numpy as np

                raw_key = (model_key or cfg.get_config_value("enhance_model_key", DEFAULT_ENHANCE_MODEL_KEY)).strip()
                if raw_key.lower() == "anime4k_fast":
                    from services.anime4k_service import Anime4KEnhancer
                    key = "anime4k_fast"
                    target_scale = min(max(float(enhance_scale), 1.0), 4.0) if enhance_scale > 0 else 2.0
                    enhancer = Anime4KEnhancer(scale=target_scale)
                    extra_ratio = 1.0
                else:
                    key_lookup = {k.lower(): k for k in IMAGE_ENHANCE_MODELS}
                    key = key_lookup.get(raw_key.lower(), raw_key)
                    if key not in IMAGE_ENHANCE_MODELS:
                        return fail(f"未知增强模型: {raw_key}（可选: anime4k_fast, {', '.join(IMAGE_ENHANCE_MODELS.keys())}）")
                    model = IMAGE_ENHANCE_MODELS[key]
                    mp = cfg.get_data_dir() / "models" / "image_enhance" / model.version / model.filename
                    if not mp.exists() and not model_key:
                        for cand_key, cand_model in IMAGE_ENHANCE_MODELS.items():
                            cand_mp = cfg.get_data_dir() / "models" / "image_enhance" / cand_model.version / cand_model.filename
                            if cand_mp.exists():
                                key, model, mp = cand_key, cand_model, cand_mp
                                break
                    if not mp.exists():
                        return fail(f"增强模型未下载: {model.display_name}（可传 model_key='anime4k_fast' 免下载实时超分）")
                    enhancer = make_image_enhancer(cfg, mp, model)
                    if enhance_scale > 0:
                        clamped = min(max(float(enhance_scale), model.min_scale), model.max_scale)
                        enhancer.set_scale(clamped)
                        extra_ratio = float(enhance_scale) / enhancer.get_scale()
                    else:
                        extra_ratio = 1.0

                try:
                    with Image.open(src) as img:
                        result = enhancer.enhance_image(img)
                    if abs(extra_ratio - 1.0) > 1e-3:
                        nw = max(1, int(round(result.width * extra_ratio)))
                        nh = max(1, int(round(result.height * extra_ratio)))
                        resample = Image.Resampling.BOX if extra_ratio < 1.0 else Image.Resampling.LANCZOS
                        result = result.resize((nw, nh), resample)
                    if denoise_strength > 0 or sharpen_strength > 0:
                        has_alpha = result.mode == "RGBA"
                        alpha_ch = result.getchannel("A") if has_alpha else None
                        rgb_arr = np.array(result.convert("RGB"))
                        bgr_arr = np.ascontiguousarray(rgb_arr[:, :, ::-1])
                        if denoise_strength > 0:
                            bgr_arr = ImageService.apply_denoise(bgr_arr, denoise_strength)
                        if sharpen_strength > 0:
                            bgr_arr = ImageService.apply_sharpen(bgr_arr, sharpen_strength)
                        result = Image.fromarray(np.ascontiguousarray(bgr_arr[:, :, ::-1]), mode="RGB")
                        if alpha_ch is not None:
                            result.putalpha(alpha_ch)
                    out = resolve_output(src, output_path or None, suffix=".png")
                    ext_low = out.suffix.lower()
                    if ext_low == ".png":
                        result.save(out, format="PNG", compress_level=3)
                    elif ext_low == ".webp":
                        result.save(out, format="WEBP", quality=92, method=4)
                    elif ext_low in (".jpg", ".jpeg"):
                        if result.mode == "RGBA":
                            bg = Image.new("RGB", result.size, (255, 255, 255))
                            bg.paste(result, mask=result.getchannel("A"))
                            result = bg
                        else:
                            result = result.convert("RGB")
                        result.save(out, format="JPEG", quality=95)
                    else:
                        result.save(out)
                finally:
                    enhancer.unload_model()
                return ok({"output_path": str(out), "model_key": key, "width": result.width, "height": result.height})
            if action == "depth":
                from constants.model_config import DEFAULT_DEPTH_MODEL_KEY, DEPTH_MODELS
                from services.depth_service import DepthEstimator, is_animated_image, is_video_path
                key = model_key or cfg.get_config_value("depth_model_key", DEFAULT_DEPTH_MODEL_KEY)
                if key not in DEPTH_MODELS:
                    return fail(f"未知深度模型: {key}")
                model = DEPTH_MODELS[key]
                mp = cfg.get_data_dir() / "models" / "depth_anything" / model.version / model.filename
                if not mp.exists():
                    return fail(f"深度模型未下载: {model.display_name}")
                estimator = DepthEstimator(mp, config_service=cfg)
                try:
                    if is_video_path(src):
                        out = resolve_output(src, output_path or None, suffix=".mp4")
                        estimator.estimate_video(src, out, grayscale=grayscale, config_service=cfg)
                    elif is_animated_image(src):
                        out = resolve_output(src, output_path or None, suffix=src.suffix.lower() or ".gif")
                        estimator.estimate_animation(src, out, grayscale=grayscale)
                    else:
                        out = resolve_output(src, output_path or None, suffix="_depth.png")
                        estimator.estimate_file(src, out, grayscale=grayscale)
                finally:
                    estimator.unload_model()
                return ok({"output_path": str(out), "model_key": key})
            if action == "face_swap":
                from constants.model_config import DEFAULT_FACE_SWAP_MODEL_KEY, FACE_SWAP_MODELS
                from services.depth_service import is_video_path
                from services.face_swap_service import FaceSwapService, imread_unicode
                if not secondary_path.strip():
                    return fail("face_swap 缺少必填参数 secondary_path（源参考人脸图片路径）")
                src_face_file = resolve_input(secondary_path)
                if not src_face_file.is_file():
                    return fail(f"源参考人脸文件不存在: {src_face_file}")
                key = model_key or cfg.get_config_value("face_swap_model_key", DEFAULT_FACE_SWAP_MODEL_KEY)
                if key not in FACE_SWAP_MODELS:
                    return fail(f"未知换脸模型套件: {key}")
                info = FACE_SWAP_MODELS[key]
                mdir = cfg.get_models_dir() / "face_swap"
                det_p = mdir / info.det_filename
                rec_p = mdir / info.rec_filename
                swap_p = mdir / info.swap_filename
                enh_p = (mdir / info.enhance_filename) if info.enhance_filename else None
                for req_p in (det_p, rec_p, swap_p):
                    if not req_p.is_file():
                        return fail(f"换脸模型未下载，请先在 MTools 模型管理或 AI 换脸界面下载: {info.display_name}")
                swapper = FaceSwapService(det_p, rec_p, swap_p, enh_p if (enh_p and enh_p.is_file()) else None, config_service=cfg)
                try:
                    profile = swapper.extract_source_face(imread_unicode(src_face_file))
                    use_enh = bool(enh_p and enh_p.is_file() and key == "inswapper_128_gfpgan")
                    if is_video_path(src):
                        out = resolve_output(src, output_path or None, suffix="_swapped.mp4")
                        swapper.swap_video_file(src, out, profile, keep_mouth=True, enhance_face=use_enh)
                    else:
                        out = resolve_output(src, output_path or None, suffix=f"_swapped{src.suffix or '.png'}")
                        swapper.swap_image_file(src, out, profile, enhance_face=use_enh)
                finally:
                    swapper.unload()
                return ok({"output_path": str(out), "model_key": key})
            if action == "ocr":
                import cv2
                import numpy as np
                from services.ocr_service import OCRService
                ocr = OCRService(cfg)
                key = model_key or cfg.get_config_value("ocr_model_key", "ppocr_v5_mobile")
                if not ocr.load_model(key):
                    return fail("OCR 模型加载失败")
                img = cv2.imdecode(np.fromfile(str(src), dtype=np.uint8), cv2.IMREAD_COLOR)
                boxes, _ = ocr.detect_text(img)
                lines = ocr.recognize_text(img, boxes)
                text_out = "\n".join(t for t, _ in lines)
                ocr.unload_model()
                return ok({"text": text_out, "lines": [{"text": t, "score": s} for t, s in lines]})
            if action == "qrcode_decode":
                from services.image_extra_service import ImageExtraService
                codes = ImageExtraService().decode_qrcodes(src)
                return ok({"codes": codes, "count": len(codes)})
            if action == "doc_scan":
                from services.image_extra_service import ImageExtraService
                out = resolve_output(src, output_path or None, suffix="_scan.png")
                return ok(ImageExtraService().scan_document(src, out, auto_crop=auto_crop, enhance_mode=enhance_mode))
            if action == "app_icon":
                from services.image_extra_service import ImageExtraService
                out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}_icons"
                targets = tuple(t.strip() for t in icon_targets.split(",") if t.strip()) or ("ico", "icns", "png_pack")
                files = ImageExtraService().generate_app_icons(
                    src, out_dir, targets=targets, corner_radius_ratio=corner_radius_ratio, padding_ratio=padding_ratio,
                )
                return ok({"output_dir": str(out_dir), "files": [str(f) for f in files]})
            if action == "screenshot_beautify":
                from services.image_extra_service import ImageExtraService
                out = resolve_output(src, output_path or None, suffix="_beautified.png")
                res = ImageExtraService().beautify_screenshot(
                    src, out, gradient=gradient, padding=padding, corner_radius=corner_radius,
                    shadow_blur=shadow_blur, window_controls=window_controls, aspect_ratio=aspect_ratio,
                )
                return ok({"output_path": str(res)})
            if action == "face_blur":
                import json
                from services.image_extra_service import ImageExtraService
                out = resolve_output(src, output_path or None, suffix=f"_blur{src.suffix}")
                extra = ImageExtraService()
                if boxes_json.strip():
                    raw_boxes = json.loads(boxes_json)
                    boxes = [tuple(int(v) for v in b[:4]) for b in raw_boxes]
                    extra.blur_regions(src, out, boxes, style=blur_style, strength=blur_strength)
                    return ok({"output_path": str(out), "faces_found": len(boxes)})
                from constants.model_config import DEFAULT_FACE_DETECTION_MODEL_KEY, FACE_DETECTION_MODELS
                from services.face_detection_service import FaceDetector
                from services.model_store import get_model_store
                key = model_key or DEFAULT_FACE_DETECTION_MODEL_KEY
                info = FACE_DETECTION_MODELS[key]
                spec = get_model_store(cfg).catalog.get(f"face:{key}")
                mp = (spec.resources[0].existing() or spec.resources[0].path) if spec else (
                    cfg.get_data_dir() / "models" / "face_detection" / info.version / info.filename
                )
                if not mp.exists():
                    return fail(f"人脸检测模型未下载: {info.display_name}")
                detector = FaceDetector(mp, cfg, confidence_threshold=0.5)
                return ok(extra.detect_and_blur_faces(src, out, detector, style=blur_style, strength=blur_strength))
            if action == "diff":
                from services.image_pro_service import ImageProService
                if not secondary_path.strip():
                    return fail("diff 缺少必填参数 secondary_path（第二张对比图片路径）")
                src_b = resolve_input(secondary_path)
                out = resolve_output(src, output_path or None, suffix="_diff.png")
                return ok(ImageProService.compare_images(src, src_b, out, mode=diff_mode, threshold=int(threshold)))
            if action == "palette":
                from services.image_pro_service import ImageProService
                poster_out = Path(output_path).expanduser().resolve() if output_path else None
                return ok(ImageProService.extract_palette(src, num_colors=int(num_colors), poster_output=poster_out))
            if action == "filter":
                from services.image_pro_service import ImageProService
                out = resolve_output(src, output_path or None, suffix=f"_{filter_preset}.png")
                res_p = ImageProService.apply_filter(
                    src, out, preset=filter_preset, brightness=brightness, contrast=contrast,
                    saturation=saturation, blur_radius=blur_radius, vignette=vignette,
                )
                return ok({"output_path": str(res_p)})
            if action == "blind_watermark":
                from services.image_pro_service import ImageProService
                if wm_op == "extract":
                    return ok(ImageProService.extract_blind_watermark(src))
                out = resolve_output(src, output_path or None, suffix="_blind_wm.png")
                return ok(ImageProService.embed_blind_watermark(src, out, text, strength=float(strength)))
            if action == "social_ascii":
                from services.image_pro_service import ImageProService
                if social_op == "barcode":
                    out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"barcode_{symbology}.png"
                    ImageProService.generate_barcode(text, out, symbology=symbology)
                    return ok({"output_path": str(out)})
                if social_op == "ascii":
                    return ok({"ascii": ImageProService.image_to_ascii(src, width=width or 72)})
                out = resolve_output(src, output_path or None, suffix=f"_{social_preset}.png")
                return ok(ImageProService.social_crop(src, out, preset=social_preset, fit_mode=fit_mode))
            if action == "subtitle_long":
                from services.image_creative_service import ImageCreativeService
                if long_op == "slice":
                    if src is None:
                        return fail("slice 模式需要 input_path")
                    out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}_slices"
                    fmt = (target_format or "png").lower().lstrip(".")
                    return ok(ImageCreativeService.slice_long_image(src, out_dir, slice_height=int(slice_height), fmt=fmt))
                raw_paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                if not raw_paths:
                    return fail("stitch 模式需要 input_paths（逗号分隔）")
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "subtitle_long.png"
                return ok(ImageCreativeService.stitch_subtitle_long_image(raw_paths, out, subtitle_ratio=float(subtitle_ratio)))
            if action == "sprite_sheet":
                from services.image_creative_service import ImageCreativeService
                if sprite_op == "unpack":
                    if src is None:
                        return fail("unpack 模式需要 input_path")
                    out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}_sprites"
                    return ok(ImageCreativeService.unpack_sprite_sheet(src, out_dir))
                raw_paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                if not raw_paths:
                    return fail("pack 模式需要 input_paths（逗号分隔）")
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "sprite_sheet.png"
                return ok(ImageCreativeService.pack_sprite_sheet(raw_paths, out, padding=int(sprite_padding), css_prefix=prefix or "icon"))
            if action == "exif_gps":
                from services.image_creative_service import ImageCreativeService
                if exif_op == "convert_coords":
                    return ok(ImageCreativeService.convert_coordinates(float(lat), float(lon), from_crs=from_crs, to_crs=to_crs))
                if exif_op == "shift_time":
                    raw_paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    if not raw_paths:
                        return fail("shift_time 需要 input_path 或 input_paths")
                    out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "exif_shifted"
                    return ok(ImageCreativeService.shift_exif_datetime(raw_paths, offset_seconds=int(offset_seconds), output_dir=out_dir, artist=author))
                if src is None:
                    return fail("extract_gps 需要 input_path")
                return ok(ImageCreativeService.extract_gps_info(src))
            if action == "wcag_wallpaper":
                from services.image_creative_service import ImageCreativeService
                if wcag_op == "wallpaper":
                    out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"wallpaper_{wallpaper_style}.png"
                    w = int(width) if width > 0 else 1920
                    h = int(height) if height > 0 else 1080
                    s = int(seed) if seed > 0 else 42
                    return ok(ImageCreativeService.generate_wallpaper(out, style=wallpaper_style, width=w, height=h, seed=s))
                return ok(ImageCreativeService.check_wcag_contrast(color or "#FFFFFF", bg_color or "#2563EB"))
            if action == "scroll_stitch":
                from services.scroll_stitch_service import ScrollStitchService
                raw_paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                if len(raw_paths) < 2:
                    return fail("scroll_stitch 需要逗号分隔的至少 2 张图片路径 (input_paths)")
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "scroll_stitched.png"
                return ok(ScrollStitchService().stitch_images(raw_paths, output_path=out))
            return fail(f"未知 action: {action}")
        except Exception as exc:
            return fail(str(exc))

    return mtools_image
