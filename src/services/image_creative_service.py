# -*- coding: utf-8 -*-
"""图片创意与工程化服务（零新增依赖，复用 Pillow + OpenCV + NumPy）：
- 电影台词长图拼接 & 公众号/小红书长图切片
- CSS Sprite 雪碧图打包 & 透明图集连通域自动拆图
- EXIF 拍摄时间批量偏移校准、版权写入与 GPS 坐标（WGS84/GCJ-02/BD-09）转换
- WCAG 2.1 无障碍配色对比度校验 & 4K 弥散渐变/Low-Poly/极光/颗粒壁纸离线生成
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter


class ImageCreativeService:
    """高阶图片创意与工程辅助服务。"""

    # ------------------------------------------------------------------ #
    # 1. 电影台词长图拼接 & 长图切片
    # ------------------------------------------------------------------ #

    @staticmethod
    def stitch_subtitle_long_image(
        image_paths: list[Path],
        output_path: Path,
        subtitle_ratio: float = 0.18,
        first_full: bool = True,
        gap: int = 0,
        bg_color: str = "#000000",
    ) -> dict[str, Any]:
        """保留首张完整画面，后续每张仅裁剪底部台词条无缝拼成电影台词长图。"""
        valid = [Path(p) for p in image_paths if Path(p).is_file()]
        if len(valid) < 2:
            raise ValueError("电影台词长图至少需要 2 张截图")
        ratio = max(0.05, min(0.6, float(subtitle_ratio)))
        gap = max(0, min(40, int(gap)))

        imgs = [Image.open(p).convert("RGB") for p in valid]
        base_w = imgs[0].width
        normalized = []
        for im in imgs:
            if im.width != base_w:
                new_h = max(1, int(round(im.height * (base_w / im.width))))
                im = im.resize((base_w, new_h), Image.Resampling.LANCZOS)
            normalized.append(im)

        strips: list[Image.Image] = []
        for idx, im in enumerate(normalized):
            if idx == 0 and first_full:
                strips.append(im)
            else:
                crop_h = max(20, int(round(im.height * ratio)))
                strips.append(im.crop((0, im.height - crop_h, im.width, im.height)))

        total_h = sum(s.height for s in strips) + gap * max(0, len(strips) - 1)
        canvas = Image.new("RGB", (base_w, total_h), bg_color)
        y = 0
        for s in strips:
            canvas.paste(s, (0, y))
            y += s.height + gap

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out)
        return {
            "output_path": str(out),
            "width": base_w,
            "height": total_h,
            "source_count": len(valid),
            "subtitle_ratio": ratio,
        }

    @staticmethod
    def slice_long_image(
        image_path: Path,
        output_dir: Path,
        slice_height: int = 1600,
        overlap: int = 0,
        fmt: str = "png",
    ) -> dict[str, Any]:
        """将超长截图/海报按固定高度切分为多张分段图。"""
        src = Path(image_path)
        if not src.is_file():
            raise FileNotFoundError(f"图片不存在: {src}")
        im = Image.open(src)
        sh = max(100, int(slice_height))
        ov = max(0, min(int(overlap), sh // 2))
        step = max(50, sh - ov)

        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = fmt.lower().lstrip(".")
        fmt_map = {"jpg": "JPEG", "jpeg": "JPEG", "jfif": "JPEG", "tif": "TIFF", "tiff": "TIFF"}
        save_fmt = fmt_map.get(ext, ext.upper())
        if save_fmt == "JPEG" and im.mode in ("RGBA", "LA", "PA", "P"):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            im = bg
        elif save_fmt == "JPEG" and im.mode != "RGB":
            im = im.convert("RGB")

        saved: list[str] = []
        y = 0
        idx = 1
        while y < im.height:
            y2 = min(im.height, y + sh)
            piece = im.crop((0, y, im.width, y2))
            p = out_dir / f"{src.stem}_part_{idx:02d}.{ext}"
            piece.save(p, format=save_fmt)
            saved.append(str(p))
            if y2 >= im.height:
                break
            y += step
            idx += 1

        return {
            "output_dir": str(out_dir),
            "slice_count": len(saved),
            "files": saved,
            "original_size": [im.width, im.height],
        }

    # ------------------------------------------------------------------ #
    # 2. CSS Sprite 雪碧图打包 & 透明图集自动拆图
    # ------------------------------------------------------------------ #

    @staticmethod
    def pack_sprite_sheet(
        image_paths: list[Path],
        output_image: Path,
        padding: int = 4,
        css_prefix: str = "icon",
    ) -> dict[str, Any]:
        """将多张图标紧凑打包为单张 PNG 雪碧图，并生成 CSS 与 JSON Atlas 坐标。"""
        valid = [Path(p) for p in image_paths if Path(p).is_file()]
        if not valid:
            raise ValueError("请至少提供 1 张图标图片")
        pad = max(0, min(32, int(padding)))

        items = [(p, Image.open(p).convert("RGBA")) for p in valid]
        # 按高度降序执行 Shelf Bin-Packing
        items.sort(key=lambda pair: pair[1].height, reverse=True)
        total_area = sum((im.width + pad) * (im.height + pad) for _, im in items)
        max_w = max(max(im.width for _, im in items) + pad * 2, int(math.sqrt(total_area) * 1.25))

        placements = []
        x, y, row_h = pad, pad, 0
        canvas_w = 0
        for p, im in items:
            if x + im.width + pad > max_w and x > pad:
                x = pad
                y += row_h + pad
                row_h = 0
            placements.append((p, im, x, y))
            canvas_w = max(canvas_w, x + im.width + pad)
            row_h = max(row_h, im.height)
            x += im.width + pad
        canvas_h = y + row_h + pad

        sheet = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        atlas = {}
        css_lines = [
            f".{css_prefix} {{",
            f'  background-image: url("{Path(output_image).name}");',
            "  background-repeat: no-repeat;",
            "  display: inline-block;",
            "}",
        ]
        seen_slugs: set[str] = set()
        for p, im, px, py in placements:
            sheet.paste(im, (px, py), im)
            base_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", p.stem).strip("-") or "sprite"
            slug = base_slug
            suffix = 2
            while slug in seen_slugs:
                slug = f"{base_slug}_{suffix}"
                suffix += 1
            seen_slugs.add(slug)
            atlas[slug] = {"x": px, "y": py, "w": im.width, "h": im.height}
            css_lines.append(
                f".{css_prefix}-{slug} {{ width: {im.width}px; height: {im.height}px; background-position: -{px}px -{py}px; }}"
            )

        out_img = Path(output_image)
        out_img.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out_img)
        return {
            "sprite_path": str(out_img),
            "width": canvas_w,
            "height": canvas_h,
            "count": len(placements),
            "css": "\n".join(css_lines),
            "atlas": atlas,
        }

    @staticmethod
    def unpack_sprite_sheet(
        image_path: Path,
        output_dir: Path,
        min_area: int = 16,
        alpha_threshold: int = 10,
    ) -> dict[str, Any]:
        """利用 OpenCV 连通域分析把透明 PNG 雪碧图自动拆分成独立子图。"""
        src = Path(image_path)
        if not src.is_file():
            raise FileNotFoundError(f"图集不存在: {src}")
        im = Image.open(src).convert("RGBA")
        arr = np.array(im)
        alpha = arr[:, :, 3]
        if int(alpha.min()) < 250:
            mask = (alpha > int(alpha_threshold)).astype(np.uint8)
        else:
            # 无透明通道时，以左上角颜色作为背景扣出前景连通域
            bg = arr[0, 0, :3].astype(np.int16)
            diff = np.abs(arr[:, :, :3].astype(np.int16) - bg).sum(axis=2)
            mask = (diff > 24).astype(np.uint8)

        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        boxes = []
        for lbl in range(1, num_labels):
            x, y, w, h, area = stats[lbl]
            if int(area) >= int(min_area):
                boxes.append((int(y // 32), int(x), int(y), int(w), int(h)))
        boxes.sort()

        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for idx, (_, x, y, w, h) in enumerate(boxes, start=1):
            piece = im.crop((x, y, x + w, y + h))
            p = out_dir / f"{src.stem}_sprite_{idx:03d}.png"
            piece.save(p)
            files.append(str(p))

        return {
            "output_dir": str(out_dir),
            "sprite_count": len(files),
            "files": files,
        }

    # ------------------------------------------------------------------ #
    # 3. EXIF 拍摄时间校准与 GPS 坐标转换（WGS84 / GCJ-02 / BD-09）
    # ------------------------------------------------------------------ #

    @classmethod
    def shift_exif_datetime(
        cls,
        image_paths: list[Path],
        offset_seconds: int = 0,
        output_dir: Optional[Path] = None,
        artist: str = "",
        copyright_text: str = "",
        make: str = "",
        model: str = "",
        explicit_datetime: str = "",
        gps_lat: Optional[float] = None,
        gps_lon: Optional[float] = None,
        gps_crs: str = "wgs84",
    ) -> dict[str, Any]:
        """批量写入/补全或偏移照片 EXIF（支持无 EXIF 原图新增拍摄时间、相机品牌型号、GPS 经纬度、作者版权）。"""
        valid = [Path(p) for p in image_paths if Path(p).is_file()]
        if not valid:
            raise ValueError("请选择至少一张照片")
        delta = timedelta(seconds=int(offset_seconds))
        fmt = "%Y:%m:%d %H:%M:%S"

        explicit_dt_parsed: Optional[datetime] = None
        if explicit_datetime and explicit_datetime.strip():
            raw_dt = explicit_datetime.strip().replace("-", ":").replace("/", ":").replace("T", " ")
            if len(raw_dt) == 16:
                raw_dt += ":00"
            explicit_dt_parsed = datetime.strptime(raw_dt[:19], fmt)

        wgs_lat: Optional[float] = None
        wgs_lon: Optional[float] = None
        if gps_lat is not None and gps_lon is not None:
            if gps_crs and gps_crs.lower() != "wgs84":
                conv = cls.convert_coordinates(float(gps_lat), float(gps_lon), gps_crs.lower(), "wgs84")["converted"]
                wgs_lat, wgs_lon = float(conv["lat"]), float(conv["lon"])
            else:
                wgs_lat, wgs_lon = float(gps_lat), float(gps_lon)
            if not (-90.0 <= wgs_lat <= 90.0 and -180.0 <= wgs_lon <= 180.0):
                raise ValueError("GPS 纬度需在 -90~90 之间，经度需在 -180~180 之间")

        def _deg_to_dms_tuple(deg_val: float) -> tuple[float, float, float]:
            abs_val = abs(deg_val)
            d = int(abs_val)
            m_float = (abs_val - d) * 60.0
            m = int(m_float)
            s = round((m_float - m) * 60.0, 4)
            return (float(d), float(m), float(s))

        results = []

        for src in valid:
            with Image.open(src) as im:
                exif = im.getexif()
                exif_sub = exif.get_ifd(34665)
                old_dt = str(exif_sub.get(36867) or exif.get(36867) or exif.get(306) or "")
                if explicit_dt_parsed is not None:
                    new_dt_str = (explicit_dt_parsed + delta).strftime(fmt)
                else:
                    if old_dt:
                        try:
                            parsed_dt = datetime.strptime(old_dt[:19], fmt)
                        except ValueError:
                            parsed_dt = datetime.fromtimestamp(src.stat().st_mtime)
                    else:
                        parsed_dt = datetime.fromtimestamp(src.stat().st_mtime)
                    new_dt_str = (parsed_dt + delta).strftime(fmt)
                exif[306] = new_dt_str          # DateTime
                exif[36867] = new_dt_str        # DateTimeOriginal
                exif[36868] = new_dt_str        # DateTimeDigitized
                exif_sub[36867] = new_dt_str
                exif_sub[36868] = new_dt_str
                if make.strip():
                    exif[271] = make.strip()    # Make (相机品牌)
                if model.strip():
                    exif[272] = model.strip()   # Model (相机型号)
                if artist.strip():
                    exif[315] = artist.strip()
                if copyright_text.strip():
                    exif[33432] = copyright_text.strip()
                if wgs_lat is not None and wgs_lon is not None:
                    gps_ifd = exif.get_ifd(34853)
                    gps_ifd[0] = b"\x02\x02\x00\x00"
                    gps_ifd[1] = "N" if wgs_lat >= 0 else "S"
                    gps_ifd[2] = _deg_to_dms_tuple(wgs_lat)
                    gps_ifd[3] = "E" if wgs_lon >= 0 else "W"
                    gps_ifd[4] = _deg_to_dms_tuple(wgs_lon)

                dst = (Path(output_dir) / src.name) if output_dir else src.with_name(f"{src.stem}_exif{src.suffix}")
                dst.parent.mkdir(parents=True, exist_ok=True)
                save_im = im.convert("RGB") if dst.suffix.lower() in (".jpg", ".jpeg") and im.mode not in ("RGB", "L") else im
                save_im.save(dst, exif=exif.tobytes())
                item_summary: dict[str, Any] = {
                    "file": str(dst),
                    "old_datetime": old_dt or "(无)",
                    "new_datetime": new_dt_str,
                }
                if make.strip() or model.strip():
                    item_summary["camera"] = f"{make.strip()} {model.strip()}".strip()
                if wgs_lat is not None and wgs_lon is not None:
                    item_summary["gps_wgs84"] = f"{wgs_lat:.6f}, {wgs_lon:.6f}"
                results.append(item_summary)

        return {"count": len(results), "results": results}

    @classmethod
    def extract_gps_info(cls, image_path: Path) -> dict[str, Any]:
        """读取图片 EXIF GPS 经纬度并同时输出 WGS84 / GCJ-02 / BD-09 坐标。"""
        src = Path(image_path)
        if not src.is_file():
            raise FileNotFoundError(f"图片不存在: {src}")
        with Image.open(src) as im:
            exif = im.getexif()
            gps_ifd = exif.get_ifd(34853) if hasattr(exif, "get_ifd") else {}
        if not gps_ifd or 2 not in gps_ifd or 4 not in gps_ifd:
            return {"has_gps": False, "file": str(src), "message": "图片中未包含 GPS 坐标信息"}

        def _to_deg(vals) -> float:
            d, m, s = [float(v) for v in vals]
            return d + m / 60.0 + s / 3600.0

        lat = _to_deg(gps_ifd[2])
        if str(gps_ifd.get(1, "N")).upper() == "S":
            lat = -lat
        lon = _to_deg(gps_ifd[4])
        if str(gps_ifd.get(3, "E")).upper() == "W":
            lon = -lon

        gcj = cls.convert_coordinates(lat, lon, "wgs84", "gcj02")
        bd = cls.convert_coordinates(lat, lon, "wgs84", "bd09")
        return {
            "has_gps": True,
            "file": str(src),
            "wgs84": {"lat": round(lat, 6), "lon": round(lon, 6)},
            "gcj02": gcj["converted"],
            "bd09": bd["converted"],
            "google_maps_url": f"https://maps.google.com/?q={lat:.6f},{lon:.6f}",
        }

    @classmethod
    def convert_coordinates(cls, lat: float, lon: float, from_crs: str = "wgs84", to_crs: str = "gcj02") -> dict[str, Any]:
        """标准 WGS84 / GCJ-02（火星坐标）/ BD-09（百度坐标）经纬度互转。"""
        a = 6378245.0
        ee = 0.00669342162296594323
        x_pi = math.pi * 3000.0 / 180.0

        def _out_of_china(la: float, lo: float) -> bool:
            return not (72.004 <= lo <= 137.8347 and 0.8293 <= la <= 55.8271)

        def _t_lat(x: float, y: float) -> float:
            ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
            ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
            ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
            ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
            return ret

        def _t_lon(x: float, y: float) -> float:
            ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
            ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
            ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
            ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
            return ret

        def _wgs_to_gcj(la: float, lo: float) -> tuple[float, float]:
            if _out_of_china(la, lo):
                return la, lo
            dlat = _t_lat(lo - 105.0, la - 35.0)
            dlon = _t_lon(lo - 105.0, la - 35.0)
            rad = la / 180.0 * math.pi
            magic = math.sin(rad)
            magic = 1 - ee * magic * magic
            sqrt_m = math.sqrt(magic)
            dlat = (dlat * 180.0) / ((a * (1 - ee)) / (magic * sqrt_m) * math.pi)
            dlon = (dlon * 180.0) / (a / sqrt_m * math.cos(rad) * math.pi)
            return la + dlat, lo + dlon

        def _gcj_to_wgs(la: float, lo: float) -> tuple[float, float]:
            if _out_of_china(la, lo):
                return la, lo
            gla, glo = _wgs_to_gcj(la, lo)
            return la * 2 - gla, lo * 2 - glo

        def _gcj_to_bd(la: float, lo: float) -> tuple[float, float]:
            z = math.sqrt(lo * lo + la * la) + 0.00002 * math.sin(la * x_pi)
            theta = math.atan2(la, lo) + 0.000003 * math.cos(lo * x_pi)
            return z * math.sin(theta) + 0.006, z * math.cos(theta) + 0.0065

        def _bd_to_gcj(la: float, lo: float) -> tuple[float, float]:
            x, y = lo - 0.0065, la - 0.006
            z = math.sqrt(x * x + y * y) - 0.00002 * math.sin(y * x_pi)
            theta = math.atan2(y, x) - 0.000003 * math.cos(x * x_pi)
            return z * math.sin(theta), z * math.cos(theta)

        f_crs, t_crs = from_crs.lower(), to_crs.lower()
        # 先统一转 WGS84
        if f_crs == "gcj02":
            w_lat, w_lon = _gcj_to_wgs(lat, lon)
        elif f_crs == "bd09":
            gla, glo = _bd_to_gcj(lat, lon)
            w_lat, w_lon = _gcj_to_wgs(gla, glo)
        else:
            w_lat, w_lon = float(lat), float(lon)

        g_lat, g_lon = _wgs_to_gcj(w_lat, w_lon)
        b_lat, b_lon = _gcj_to_bd(g_lat, g_lon)

        mapping = {
            "wgs84": {"lat": round(w_lat, 6), "lon": round(w_lon, 6)},
            "gcj02": {"lat": round(g_lat, 6), "lon": round(g_lon, 6)},
            "bd09": {"lat": round(b_lat, 6), "lon": round(b_lon, 6)},
        }
        return {
            "from": f_crs,
            "to": t_crs,
            "converted": mapping.get(t_crs, mapping["gcj02"]),
            "all": mapping,
        }

    # ------------------------------------------------------------------ #
    # 4. WCAG 2.1 无障碍配色对比度 & 4K 弥散渐变 / Low-Poly / 颗粒壁纸
    # ------------------------------------------------------------------ #

    @staticmethod
    def _parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
        s = (hex_color or "").strip().lstrip("#")
        if len(s) == 3:
            s = "".join(c * 2 for c in s)
        if len(s) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", s):
            raise ValueError(f"无效的 HEX 颜色: {hex_color}")
        return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)

    @classmethod
    def check_wcag_contrast(cls, fg_hex: str, bg_hex: str) -> dict[str, Any]:
        """计算 WCAG 2.1 相对亮度与对比度，评估 AA/AAA 合规性并推荐合规前景色。"""
        fg = cls._parse_hex_rgb(fg_hex)
        bg = cls._parse_hex_rgb(bg_hex)

        def _lum(rgb: tuple[int, int, int]) -> float:
            vals = []
            for ch in rgb:
                c = ch / 255.0
                vals.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
            return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]

        def _ratio(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
            l1, l2 = _lum(c1), _lum(c2)
            hi, lo = max(l1, l2), min(l1, l2)
            return (hi + 0.05) / (lo + 0.05)

        ratio = _ratio(fg, bg)
        # 若不满足 AA (4.5)，自动向黑或白插值寻找最近合规色
        suggested = f"#{fg[0]:02X}{fg[1]:02X}{fg[2]:02X}"
        if ratio < 4.5:
            target = (255, 255, 255) if _lum(bg) < 0.5 else (0, 0, 0)
            for step in range(1, 101):
                t = step / 100.0
                cand = tuple(int(round(fg[i] + (target[i] - fg[i]) * t)) for i in range(3))
                if _ratio(cand, bg) >= 4.5:
                    suggested = f"#{cand[0]:02X}{cand[1]:02X}{cand[2]:02X}"
                    break

        return {
            "fg": f"#{fg[0]:02X}{fg[1]:02X}{fg[2]:02X}",
            "bg": f"#{bg[0]:02X}{bg[1]:02X}{bg[2]:02X}",
            "contrast_ratio": round(ratio, 2),
            "aa_normal": ratio >= 4.5,
            "aa_large": ratio >= 3.0,
            "aaa_normal": ratio >= 7.0,
            "aaa_large": ratio >= 4.5,
            "suggested_aa_fg": suggested,
        }

    @classmethod
    def generate_wallpaper(
        cls,
        output_path: Path,
        style: str = "mesh",
        width: int = 1920,
        height: int = 1080,
        colors: Optional[list[str]] = None,
        seed: int = 42,
    ) -> dict[str, Any]:
        """离线程序化渲染高清壁纸（mesh 弥散渐变 / aurora 极光 / lowpoly 几何 / grain 胶片颗粒）。"""
        w = max(320, min(int(width), 3840))
        h = max(240, min(int(height), 2160))
        palette_hex = colors or ["#0F172A", "#4F46E5", "#EC4899", "#06B6D4"]
        palette = [np.array(cls._parse_hex_rgb(c), dtype=np.float32) for c in palette_hex[:5]]
        while len(palette) < 3:
            palette.append(palette[-1])

        rng = np.random.default_rng(int(seed))
        # 在较低分辨率计算平滑场再高质量上采样，4K 也能毫秒级出图
        rw, rh = min(w, 640), min(h, 360)
        yy, xx = np.mgrid[0:rh, 0:rw].astype(np.float32)
        xn, yn = xx / max(1, rw - 1), yy / max(1, rh - 1)

        st = (style or "mesh").lower()
        if st == "lowpoly":
            im_small = Image.new("RGB", (rw, rh), tuple(int(v) for v in palette[0]))
            draw = ImageDraw.Draw(im_small)
            gx, gy = 10, 6
            pts = []
            for j in range(gy + 1):
                row = []
                for i in range(gx + 1):
                    px = i * rw / gx + (0 if i in (0, gx) else float(rng.uniform(-rw / gx * 0.35, rw / gx * 0.35)))
                    py = j * rh / gy + (0 if j in (0, gy) else float(rng.uniform(-rh / gy * 0.35, rh / gy * 0.35)))
                    row.append((px, py))
                pts.append(row)
            for j in range(gy):
                for i in range(gx):
                    tris = [
                        (pts[j][i], pts[j][i + 1], pts[j + 1][i]),
                        (pts[j][i + 1], pts[j + 1][i + 1], pts[j + 1][i]),
                    ]
                    for tri in tris:
                        cx = sum(p[0] for p in tri) / 3.0 / rw
                        cy = sum(p[1] for p in tri) / 3.0 / rh
                        mix = np.clip(cx * 0.65 + cy * 0.35 + float(rng.uniform(-0.08, 0.08)), 0.0, 1.0)
                        c_idx = mix * (len(palette) - 1)
                        k0 = int(math.floor(c_idx))
                        k1 = min(len(palette) - 1, k0 + 1)
                        f = c_idx - k0
                        col = palette[k0] * (1 - f) + palette[k1] * f
                        draw.polygon(tri, fill=tuple(int(np.clip(v, 0, 255)) for v in col))
            img = im_small.resize((w, h), Image.Resampling.BILINEAR)
        else:
            # mesh / aurora / grain 均采用多核高斯弥散光斑场
            canvas = np.zeros((rh, rw, 3), dtype=np.float32)
            canvas[:, :] = palette[0]
            weights_sum = np.ones((rh, rw, 1), dtype=np.float32) * 0.35
            blob_count = 6 if st == "aurora" else 5
            for bi in range(blob_count):
                cx = float(rng.uniform(0.1, 0.9))
                cy = float(rng.uniform(0.15, 0.85))
                sx = float(rng.uniform(0.22, 0.45)) if st != "aurora" else float(rng.uniform(0.35, 0.65))
                sy = float(rng.uniform(0.22, 0.45)) if st != "aurora" else float(rng.uniform(0.12, 0.25))
                if st == "aurora":
                    wave = 0.08 * np.sin(xn * 6.0 + bi)
                    dist = ((xn - cx) / sx) ** 2 + ((yn + wave - cy) / sy) ** 2
                else:
                    dist = ((xn - cx) / sx) ** 2 + ((yn - cy) / sy) ** 2
                w_map = np.exp(-dist * 1.8)[:, :, None]
                col = palette[(bi + 1) % len(palette)]
                canvas += w_map * col
                weights_sum += w_map
            canvas = np.clip(canvas / weights_sum, 0, 255).astype(np.uint8)
            img = Image.fromarray(canvas, mode="RGB").resize((w, h), Image.Resampling.BICUBIC)
            if st == "grain":
                arr = np.array(img, dtype=np.int16)
                noise = rng.normal(0, 9.5, size=(h, w, 1)).astype(np.int16)
                arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
                img = Image.fromarray(arr, mode="RGB")

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out)
        return {
            "output_path": str(out),
            "style": st,
            "width": w,
            "height": h,
            "seed": int(seed),
        }
