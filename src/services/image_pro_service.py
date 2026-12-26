# -*- coding: utf-8 -*-
"""零依赖进阶图片服务：像素差异对比、主色调色卡、滤镜调色、DCT盲水印、社媒裁剪/条形码/ASCII字符画。"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont


class ImageProService:
    """复用 Pillow / OpenCV / NumPy 的图片进阶处理服务。"""

    # ==================== 1. 图片像素差异对比 ====================

    @classmethod
    def compare_images(
        cls,
        image_a: Path,
        image_b: Path,
        output_path: Optional[Path] = None,
        mode: str = "highlight",
        threshold: int = 15,
    ) -> dict[str, Any]:
        """对比两张图片，计算像素误差、PSNR、相似度和变化区域，并输出差异可视化图。"""
        pa = Path(image_a).expanduser().resolve()
        pb = Path(image_b).expanduser().resolve()
        im_a = Image.open(pa).convert("RGB")
        im_b = Image.open(pb).convert("RGB")
        if im_b.size != im_a.size:
            im_b = im_b.resize(im_a.size, Image.Resampling.LANCZOS)

        arr_a = np.asarray(im_a, dtype=np.float32)
        arr_b = np.asarray(im_b, dtype=np.float32)
        diff_abs = np.abs(arr_a - arr_b)
        diff_gray = diff_abs.mean(axis=2)

        mae = float(diff_abs.mean())
        mse = float(np.mean((arr_a - arr_b) ** 2))
        rmse = math.sqrt(mse)
        psnr = 99.99 if mse < 1e-6 else round(10.0 * math.log10((255.0 ** 2) / mse), 2)
        changed_mask = diff_gray > float(max(0, threshold))
        changed_ratio = float(changed_mask.mean()) * 100.0
        similarity = max(0.0, min(100.0, 100.0 - (mae / 255.0) * 100.0))

        out_str = ""
        if output_path is not None:
            out_p = Path(output_path).expanduser().resolve()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            m = (mode or "highlight").strip().lower()
            if m == "heatmap":
                norm = np.clip(diff_gray * 3.0, 0, 255).astype(np.uint8)
                heat_bgr = cv2.applyColorMap(norm, cv2.COLORMAP_JET)
                heat_rgb = cv2.cvtColor(heat_bgr, cv2.COLOR_BGR2RGB)
                Image.fromarray(heat_rgb).save(out_p)
            elif m == "side_by_side":
                vis = arr_a.astype(np.uint8).copy()
                vis[changed_mask] = np.array([255, 48, 80], dtype=np.uint8)
                w, h = im_a.size
                canvas = Image.new("RGB", (w * 3, h))
                canvas.paste(im_a, (0, 0))
                canvas.paste(im_b, (w, 0))
                canvas.paste(Image.fromarray(vis), (w * 2, 0))
                canvas.save(out_p)
            else:
                # highlight: 在原图上用鲜红高亮变化像素，其余变暗
                vis = (arr_a * 0.45).astype(np.uint8)
                vis[changed_mask] = np.array([255, 45, 85], dtype=np.uint8)
                Image.fromarray(vis).save(out_p)
            out_str = str(out_p)

        return {
            "width": im_a.size[0],
            "height": im_a.size[1],
            "mae": round(mae, 3),
            "rmse": round(rmse, 3),
            "psnr": psnr,
            "similarity_percent": round(similarity, 2),
            "changed_pixels": int(changed_mask.sum()),
            "changed_percent": round(changed_ratio, 3),
            "output_path": out_str,
        }

    # ==================== 2. 主色调提取与色卡海报 ====================

    @classmethod
    def extract_palette(
        cls,
        image_path: Path,
        num_colors: int = 6,
        poster_output: Optional[Path] = None,
    ) -> dict[str, Any]:
        """用 OpenCV K-Means 提取图片 Top N 主色调并可选生成色卡海报图与 CSS 变量。"""
        src = Path(image_path).expanduser().resolve()
        im = Image.open(src).convert("RGB")
        thumb = im.copy()
        thumb.thumbnail((220, 220))
        pixels = np.asarray(thumb, dtype=np.float32).reshape(-1, 3)

        k = max(1, min(int(num_colors), min(12, len(pixels))))
        if k == 1 or len(pixels) < 2:
            labels = np.zeros((len(pixels), 1), dtype=np.int32)
            centers = pixels.mean(axis=0, keepdims=True)
        else:
            criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
            _, labels, centers = cv2.kmeans(pixels, k, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
        counts = np.bincount(labels.flatten(), minlength=k)
        total = float(counts.sum()) or 1.0

        order = np.argsort(-counts)
        colors: list[dict[str, Any]] = []
        css_lines = [":root {"]
        for rank, idx in enumerate(order, start=1):
            r, g, b = [int(round(c)) for c in centers[idx]]
            hex_code = f"#{r:02X}{g:02X}{b:02X}"
            pct = round(float(counts[idx]) / total * 100.0, 2)
            colors.append({"hex": hex_code, "rgb": [r, g, b], "percent": pct})
            css_lines.append(f"  --palette-{rank}: {hex_code}; /* {pct}% */")
        css_lines.append("}")

        poster_path_str = ""
        if poster_output is not None:
            out_p = Path(poster_output).expanduser().resolve()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            img_w, img_h = im.size
            scale = min(1.0, 1080.0 / max(1, img_w))
            pw, ph = max(360, int(img_w * scale)), max(200, int(img_h * scale))
            resized = im.resize((pw, ph), Image.Resampling.LANCZOS)
            swatch_h = 110
            canvas = Image.new("RGB", (pw, ph + swatch_h), (24, 24, 28))
            canvas.paste(resized, (0, 0))
            draw = ImageDraw.Draw(canvas)
            font = ImageFont.load_default()
            cell_w = pw / len(colors)
            for idx, c in enumerate(colors):
                x0 = int(idx * cell_w)
                x1 = int((idx + 1) * cell_w) if idx < len(colors) - 1 else pw
                rgb = tuple(c["rgb"])
                draw.rectangle([x0, ph, x1, ph + swatch_h], fill=rgb)
                luma = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
                txt_col = (20, 20, 20) if luma > 140 else (245, 245, 245)
                draw.text((x0 + 8, ph + swatch_h - 32), f"{c['hex']} {c['percent']}%", fill=txt_col, font=font)
            canvas.save(out_p)
            poster_path_str = str(out_p)

        return {
            "colors": colors,
            "css_variables": "\n".join(css_lines),
            "poster_path": poster_path_str,
        }

    # ==================== 3. 图片滤镜与调色工坊 ====================

    FILTER_PRESETS = ("none", "vintage", "bw_dramatic", "cool", "warm", "sketch", "pixel_art", "cyberpunk")

    @classmethod
    def apply_filter(
        cls,
        image_path: Path,
        output_path: Path,
        preset: str = "none",
        brightness: float = 1.0,
        contrast: float = 1.0,
        saturation: float = 1.0,
        warmth: float = 0.0,
        blur_radius: float = 0.0,
        vignette: float = 0.0,
        pixel_size: int = 1,
    ) -> Path:
        """应用滤镜预设与亮度/对比度/饱和度/色温/暗角/像素画调节。"""
        src = Path(image_path).expanduser().resolve()
        out_p = Path(output_path).expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)

        im = Image.open(src).convert("RGB")
        p = (preset or "none").strip().lower()

        if p == "sketch":
            gray = cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2GRAY)
            inv = 255 - gray
            blur = cv2.GaussianBlur(inv, (21, 21), 0)
            sketch = cv2.divide(gray, 255 - blur, scale=256.0)
            im = Image.fromarray(cv2.cvtColor(sketch, cv2.COLOR_GRAY2RGB))
        elif p == "pixel_art":
            px = max(6, int(pixel_size) if pixel_size > 1 else 12)
            w, h = im.size
            small = im.resize((max(1, w // px), max(1, h // px)), Image.Resampling.BILINEAR)
            im = small.resize((w, h), Image.Resampling.NEAREST)
        elif p == "vintage":
            arr = np.asarray(im, dtype=np.float32)
            sepia = np.array([[0.393, 0.769, 0.189], [0.349, 0.686, 0.168], [0.272, 0.534, 0.131]], dtype=np.float32)
            arr = np.clip(arr @ sepia.T * 0.85 + arr * 0.15, 0, 255).astype(np.uint8)
            im = Image.fromarray(arr)
            vignette = max(vignette, 0.35)
        elif p == "bw_dramatic":
            im = im.convert("L").convert("RGB")
            contrast = contrast * 1.35
        elif p == "cool":
            warmth -= 25.0
        elif p == "warm":
            warmth += 25.0
        elif p == "cyberpunk":
            arr = np.asarray(im, dtype=np.float32)
            arr[:, :, 0] = np.clip(arr[:, :, 0] * 1.2 + 12, 0, 255)
            arr[:, :, 1] = np.clip(arr[:, :, 1] * 0.88, 0, 255)
            arr[:, :, 2] = np.clip(arr[:, :, 2] * 1.25 + 18, 0, 255)
            im = Image.fromarray(arr.astype(np.uint8))

        if abs(brightness - 1.0) > 1e-3:
            im = ImageEnhance.Brightness(im).enhance(max(0.1, min(brightness, 3.0)))
        if abs(contrast - 1.0) > 1e-3:
            im = ImageEnhance.Contrast(im).enhance(max(0.1, min(contrast, 3.0)))
        if abs(saturation - 1.0) > 1e-3:
            im = ImageEnhance.Color(im).enhance(max(0.0, min(saturation, 3.0)))
        if abs(warmth) > 0.5:
            arr = np.asarray(im, dtype=np.float32)
            arr[:, :, 0] = np.clip(arr[:, :, 0] + warmth, 0, 255)
            arr[:, :, 2] = np.clip(arr[:, :, 2] - warmth, 0, 255)
            im = Image.fromarray(arr.astype(np.uint8))
        if blur_radius > 0.05:
            im = im.filter(ImageFilter.GaussianBlur(radius=min(float(blur_radius), 30.0)))
        if pixel_size > 1 and p != "pixel_art":
            px = min(int(pixel_size), 64)
            w, h = im.size
            im = im.resize((max(1, w // px), max(1, h // px)), Image.Resampling.BILINEAR).resize((w, h), Image.Resampling.NEAREST)
        if vignette > 0.01:
            arr = np.asarray(im, dtype=np.float32)
            h, w = arr.shape[:2]
            yy, xx = np.ogrid[:h, :w]
            cy, cx = h / 2.0, w / 2.0
            dist = np.sqrt(((xx - cx) / max(1.0, cx)) ** 2 + ((yy - cy) / max(1.0, cy)) ** 2)
            mask = np.clip(1.0 - float(vignette) * (dist ** 2), 0.15, 1.0)[..., None]
            im = Image.fromarray(np.clip(arr * mask, 0, 255).astype(np.uint8))

        im.save(out_p)
        return out_p

    # ==================== 4. 频域隐形盲水印（DCT 嵌入与提取） ====================

    _WM_MAGIC = b"MT"

    @classmethod
    def embed_blind_watermark(
        cls,
        image_path: Path,
        output_path: Path,
        watermark_text: str,
        strength: float = 28.0,
    ) -> dict[str, Any]:
        """在亮度通道 8x8 DCT 中频系数中冗余嵌入不可见文本盲水印。"""
        payload = (watermark_text or "").encode("utf-8")
        if not payload:
            raise ValueError("盲水印文本不能为空")
        if len(payload) > 120:
            raise ValueError("盲水印文本不能超过 120 字节")

        packet = cls._WM_MAGIC + len(payload).to_bytes(2, "big") + payload
        bits = [int(b) for byte in packet for b in f"{byte:08b}"]

        src = Path(image_path).expanduser().resolve()
        out_p = Path(output_path).expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)

        raw_bytes = np.fromfile(str(src), dtype=np.uint8)
        bgr = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR) if raw_bytes.size else None
        if bgr is None:
            raise ValueError(f"无法读取图片: {src}")
        ycrcb = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb).astype(np.float32)
        y_chan = ycrcb[:, :, 0]
        h, w = y_chan.shape
        bh, bw = h // 8, w // 8
        total_blocks = bh * bw
        if total_blocks < len(bits):
            raise ValueError(f"图片分辨率过小（可用 8x8 块 {total_blocks} < 所需比特 {len(bits)}）")

        delta = max(8.0, min(float(strength), 80.0))
        block_idx = 0
        for r in range(bh):
            for c in range(bw):
                bit = bits[block_idx % len(bits)]
                blk = y_chan[r * 8 : (r + 1) * 8, c * 8 : (c + 1) * 8]
                dct_blk = cv2.dct(blk)
                c1, c2 = dct_blk[3, 4], dct_blk[4, 3]
                avg = (c1 + c2) * 0.5
                if bit == 1:
                    if c1 - c2 < delta:
                        dct_blk[3, 4] = avg + delta * 0.55
                        dct_blk[4, 3] = avg - delta * 0.55
                else:
                    if c2 - c1 < delta:
                        dct_blk[3, 4] = avg - delta * 0.55
                        dct_blk[4, 3] = avg + delta * 0.55
                y_chan[r * 8 : (r + 1) * 8, c * 8 : (c + 1) * 8] = cv2.idct(dct_blk)
                block_idx += 1

        ycrcb[:, :, 0] = np.clip(y_chan, 0, 255)
        out_bgr = cv2.cvtColor(ycrcb.astype(np.uint8), cv2.COLOR_YCrCb2BGR)
        ext = out_p.suffix.lower() or ".png"
        ok, buf = cv2.imencode(ext, out_bgr)
        if not ok:
            raise ValueError(f"编码盲水印图片失败: {out_p}")
        buf.tofile(str(out_p))
        return {
            "output_path": str(out_p),
            "bits_embedded": len(bits),
            "redundancy": total_blocks // len(bits),
        }

    @classmethod
    def extract_blind_watermark(cls, image_path: Path) -> dict[str, Any]:
        """从含盲水印的图片中通过多块多数投票提取隐形文本。"""
        src = Path(image_path).expanduser().resolve()
        raw_bytes = np.fromfile(str(src), dtype=np.uint8)
        bgr = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR) if raw_bytes.size else None
        if bgr is None:
            raise ValueError(f"无法读取图片: {src}")
        ycrcb = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb).astype(np.float32)
        y_chan = ycrcb[:, :, 0]
        h, w = y_chan.shape
        bh, bw = h // 8, w // 8
        raw_votes: list[int] = []
        for r in range(bh):
            for c in range(bw):
                blk = y_chan[r * 8 : (r + 1) * 8, c * 8 : (c + 1) * 8]
                dct_blk = cv2.dct(blk)
                raw_votes.append(1 if dct_blk[3, 4] >= dct_blk[4, 3] else 0)

        if len(raw_votes) < 32:
            return {"found": False, "text": "", "message": "图片过小，未检测到有效盲水印"}

        def _bits_to_bytes(bit_list: list[int]) -> bytes:
            out = bytearray()
            for i in range(0, len(bit_list) - 7, 8):
                val = 0
                for b in bit_list[i : i + 8]:
                    val = (val << 1) | b
                out.append(val)
            return bytes(out)

        # 先尝试在合理包长度（4 + 1..120 字节）内通过多数表决匹配魔数 "MT" 和长度字段
        for payload_len in range(1, 121):
            pkt_bits = (4 + payload_len) * 8
            if pkt_bits > len(raw_votes):
                break
            voted: list[int] = []
            for bit_i in range(pkt_bits):
                samples = raw_votes[bit_i::pkt_bits]
                voted.append(1 if sum(samples) * 2 >= len(samples) else 0)
            hdr = _bits_to_bytes(voted[:32])
            if hdr[:2] == cls._WM_MAGIC and int.from_bytes(hdr[2:4], "big") == payload_len:
                body = _bits_to_bytes(voted[32:])
                try:
                    text = body.decode("utf-8")
                    return {"found": True, "text": text, "bytes_len": payload_len}
                except UnicodeDecodeError:
                    continue

        return {"found": False, "text": "", "message": "未检测到 MTools DCT 盲水印（图片可能经过重度压缩或裁剪）"}

    # ==================== 5. 社媒预设裁剪 + 一维条形码 + ASCII 字符画 ====================

    SOCIAL_PRESETS: dict[str, tuple[int, int, str]] = {
        "xiaohongshu_3_4": (1242, 1660, "小红书竖图 (3:4)"),
        "wechat_cover": (900, 383, "公众号封面 (2.35:1)"),
        "bilibili_cover": (1280, 720, "B站 / YouTube 封面 (16:9)"),
        "avatar_1_1": (1080, 1080, "方形头像 / 电商主图 (1:1)"),
        "phone_9_16": (1080, 1920, "抖音 / 手机壁纸 (9:16)"),
        "banner_16_9": (1920, 1080, "横版高清海报 (16:9)"),
    }

    @classmethod
    def social_crop(
        cls,
        image_path: Path,
        output_path: Path,
        preset: str = "xiaohongshu_3_4",
        fit_mode: str = "cover",
        bg_color: str = "#FFFFFF",
    ) -> dict[str, Any]:
        """按社交媒体尺寸预设居中裁剪（cover）或留白填充（contain）。"""
        if preset not in cls.SOCIAL_PRESETS:
            raise ValueError(f"未知社媒尺寸预设: {preset}")
        tw, th, label = cls.SOCIAL_PRESETS[preset]
        src = Path(image_path).expanduser().resolve()
        out_p = Path(output_path).expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)

        im = Image.open(src).convert("RGB")
        sw, sh = im.size
        if fit_mode == "contain":
            scale = min(tw / sw, th / sh)
            nw, nh = max(1, int(sw * scale)), max(1, int(sh * scale))
            resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
            canvas = Image.new("RGB", (tw, th), bg_color)
            canvas.paste(resized, ((tw - nw) // 2, (th - nh) // 2))
            canvas.save(out_p)
        else:
            scale = max(tw / sw, th / sh)
            nw, nh = max(tw, int(round(sw * scale))), max(th, int(round(sh * scale)))
            resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
            left = (nw - tw) // 2
            top = (nh - th) // 2
            resized.crop((left, top, left + tw, top + th)).save(out_p)

        return {"output_path": str(out_p), "width": tw, "height": th, "preset_label": label}

    # 标准 Code 39 编码表（纯 Python + Pillow 绘制，无额外依赖）
    _CODE39_MAP: dict[str, str] = {
        "0": "nnnwwnwnn", "1": "wnnwnnnnw", "2": "nnwwnnnnw", "3": "wnwwnnnnn",
        "4": "nnnwwnnnw", "5": "wnnwwnnnn", "6": "nnwwwnnnn", "7": "nnnwnnwnw",
        "8": "wnnwnnwnn", "9": "nnwwnnwnn", "A": "wnnnnwnnw", "B": "nnwnnwnnw",
        "C": "wnwnnwnnn", "D": "nnnnwwnnw", "E": "wnnnwwnnn", "F": "nnwnwwnnn",
        "G": "nnnnnwwnw", "H": "wnnnnwwnn", "I": "nnwnnwwnn", "J": "nnnnwwwnn",
        "K": "wnnnnnnww", "L": "nnwnnnnww", "M": "wnwnnnnwn", "N": "nnnnwnnww",
        "O": "wnnnwnnwn", "P": "nnwnwnnwn", "Q": "nnnnnnwww", "R": "wnnnnnwwn",
        "S": "nnwnnnwwn", "T": "nnnnwnwwn", "U": "wwnnnnnnw", "V": "nwwnnnnnw",
        "W": "wwwnnnnnn", "X": "nwnnwnnnw", "Y": "wwnnwnnnn", "Z": "nwwnwnnnn",
        "-": "nwnnnnwnw", ".": "wwnnnnwnn", " ": "nwwnnnwnn", "$": "nwnwnwnnn",
        "/": "nwnwnnnwn", "+": "nwnnnwnwn", "%": "nnnwnwnwn", "*": "nwnnwnwnn",
    }

    # Code 128 模块宽度表（107 个符号）
    _CODE128_PATTERNS: list[str] = [
        "212222", "222122", "222221", "121223", "121322", "131222", "122213", "122312", "132212", "221213",
        "221312", "231212", "112232", "122132", "122231", "113222", "123122", "123221", "223211", "221132",
        "221231", "213212", "223112", "312131", "311222", "321122", "321221", "312212", "322112", "322211",
        "212123", "212321", "232121", "111323", "131123", "131321", "112313", "132113", "132311", "211313",
        "231113", "231311", "112133", "112331", "132131", "113123", "113321", "133121", "313121", "211331",
        "231131", "213113", "213311", "213131", "311123", "311321", "331121", "312113", "312311", "332111",
        "314111", "221411", "431111", "111224", "111422", "121124", "121421", "141122", "141221", "112214",
        "112412", "122114", "122411", "142112", "142211", "241211", "221114", "413111", "241112", "134111",
        "111242", "121142", "121241", "114212", "124112", "124211", "411212", "421112", "421211", "212141",
        "214121", "412121", "111143", "111341", "131141", "114113", "114311", "411113", "411311", "113141",
        "114131", "311141", "411131", "211412", "211214", "211232", "2331112",
    ]

    @classmethod
    def generate_barcode(
        cls,
        data: str,
        output_path: Path,
        symbology: str = "code128",
        module_width: int = 3,
        bar_height: int = 110,
        show_text: bool = True,
    ) -> Path:
        """纯 Python + Pillow 生成标准 Code 128B 或 Code 39 一维条形码 PNG。"""
        text = (data or "").strip()
        if not text:
            raise ValueError("条形码内容不能为空")
        sym = (symbology or "code128").strip().lower()
        bars: list[tuple[bool, int]] = []

        if sym == "code39":
            up = text.upper()
            for ch in up:
                if ch not in cls._CODE39_MAP or ch == "*":
                    raise ValueError(f"Code 39 不支持字符: {ch}")
            full = f"*{up}*"
            for idx, ch in enumerate(full):
                pat = cls._CODE39_MAP[ch]
                for i, sym_w in enumerate(pat):
                    bars.append((i % 2 == 0, 3 if sym_w == "w" else 1))
                if idx < len(full) - 1:
                    bars.append((False, 1))
        else:
            # Code 128B (ASCII 32..126)
            codes = [104]  # Start B
            for ch in text:
                o = ord(ch)
                if o < 32 or o > 126:
                    raise ValueError(f"Code 128B 仅支持可见 ASCII 字符，发现: {ch!r}")
                codes.append(o - 32)
            checksum = codes[0]
            for pos, c in enumerate(codes[1:], start=1):
                checksum += pos * c
            codes.append(checksum % 103)
            codes.append(106)  # Stop
            for c in codes:
                pat = cls._CODE128_PATTERNS[c]
                for i, digit in enumerate(pat):
                    bars.append((i % 2 == 0, int(digit)))

        mw = max(1, min(int(module_width), 10))
        bh = max(40, min(int(bar_height), 400))
        quiet = mw * 10
        total_units = sum(u for _, u in bars)
        img_w = quiet * 2 + total_units * mw
        text_h = 28 if show_text else 0
        img_h = bh + 20 + text_h

        canvas = Image.new("RGB", (img_w, img_h), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        x = quiet
        for is_bar, units in bars:
            w_px = units * mw
            if is_bar:
                draw.rectangle([x, 10, x + w_px - 1, 10 + bh], fill=(0, 0, 0))
            x += w_px

        if show_text:
            font = ImageFont.load_default()
            bbox = draw.textbbox((0, 0), text, font=font)
            tw = bbox[2] - bbox[0]
            draw.text(((img_w - tw) // 2, 16 + bh), text, fill=(0, 0, 0), font=font)

        out_p = Path(output_path).expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_p)
        return out_p

    @classmethod
    def image_to_ascii(
        cls,
        image_path: Path,
        width: int = 72,
        charset: str = "@%#*+=-:. ",
        invert: bool = False,
    ) -> str:
        """将图片转换为灰度 ASCII 字符画。"""
        src = Path(image_path).expanduser().resolve()
        im = Image.open(src).convert("L")
        chars = charset or "@%#*+=-:. "
        if invert:
            chars = chars[::-1]
        target_w = max(16, min(int(width), 200))
        sw, sh = im.size
        aspect = sh / max(1, sw)
        target_h = max(8, int(target_w * aspect * 0.5))
        resized = im.resize((target_w, target_h), Image.Resampling.BILINEAR)
        arr = np.asarray(resized, dtype=np.float32)
        indices = np.clip((arr / 255.0 * (len(chars) - 1)).astype(np.int32), 0, len(chars) - 1)
        return "\n".join("".join(chars[i] for i in row) for row in indices)
