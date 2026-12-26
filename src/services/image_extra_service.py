# -*- coding: utf-8 -*-
"""零新增依赖图像扩展处理服务模块。

基于项目已有 Pillow、OpenCV、NumPy 与 FaceDetector，提供：
1. AI 人脸检测自动打码 / 区域马赛克
2. 二维码批量识别解码
3. 文档拍照透视矫正 & 去阴影漂白
4. App 图标生成器 (.ico / .icns / 多尺寸 PNG)
5. 截图美化（离线 Shots.so 风格渐变背景、圆角、阴影、macOS 标题栏）
6. 相似 / 重复图片检测（SHA-256 + dHash 感知哈希聚类）
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Optional, TYPE_CHECKING

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

if TYPE_CHECKING:
    from services.face_detection_service import FaceDetector


GRADIENT_PRESETS: dict[str, tuple[str, str]] = {
    "sunset": ("#FF7E5F", "#FEB47B"),
    "ocean": ("#2193B0", "#6DD5ED"),
    "lavender": ("#8E2DE2", "#4A00E0"),
    "mint": ("#11998E", "#38EF7D"),
    "midnight": ("#0F2027", "#2C5364"),
    "peach": ("#FF9A9E", "#FAD0C4"),
    "aurora": ("#4776E6", "#8E54E9"),
    "slate": ("#334155", "#64748B"),
}


def _imread_unicode(path: Path) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法读取图片文件: {path}")
    return img


def _imwrite_unicode(path: Path, img: np.ndarray) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = path.suffix or ".png"
    ok_flag, buf = cv2.imencode(ext, img)
    if not ok_flag:
        raise RuntimeError(f"无法编码输出图片: {path}")
    buf.tofile(str(path))
    return path


def _hex_to_rgb(color: str, default: tuple[int, int, int] = (255, 255, 255)) -> tuple[int, int, int]:
    raw = (color or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    if len(raw) != 6:
        return default
    try:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
    except ValueError:
        return default


def _order_quad_points(pts: np.ndarray) -> np.ndarray:
    rect = np.zeros((4, 2), dtype="float32")
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]  # top-left
    rect[2] = pts[np.argmax(s)]  # bottom-right
    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]  # top-right
    rect[3] = pts[np.argmax(diff)]  # bottom-left
    return rect


class ImageExtraService:
    """零依赖扩展图像处理服务。"""

    def blur_regions(
        self,
        image_path: Path,
        output_path: Path,
        boxes: list[tuple[int, int, int, int]],
        *,
        style: str = "gaussian",
        strength: int = 25,
        expand_ratio: float = 0.15,
    ) -> Path:
        """对指定矩形区域 (x, y, w, h) 进行隐私打码。"""
        img = _imread_unicode(Path(image_path))
        h_img, w_img = img.shape[:2]

        for bx, by, bw, bh in boxes:
            if bw <= 0 or bh <= 0:
                continue
            pad_x = int(bw * expand_ratio)
            pad_y = int(bh * expand_ratio)
            x1 = max(0, int(bx) - pad_x)
            y1 = max(0, int(by) - pad_y)
            x2 = min(w_img, int(bx + bw) + pad_x)
            y2 = min(h_img, int(by + bh) + pad_y)
            if x2 <= x1 or y2 <= y1:
                continue

            roi = img[y1:y2, x1:x2]
            if style == "mosaic":
                # strength 越大马赛克块越大（单调增强，覆盖 1-50+）
                block = max(2, min(max(x2 - x1, y2 - y1), int(round(max(1, strength)))))
                small_w = max(1, (x2 - x1) // block)
                small_h = max(1, (y2 - y1) // block)
                small = cv2.resize(roi, (small_w, small_h), interpolation=cv2.INTER_LINEAR)
                img[y1:y2, x1:x2] = cv2.resize(small, (x2 - x1, y2 - y1), interpolation=cv2.INTER_NEAREST)
            elif style == "solid":
                img[y1:y2, x1:x2] = (32, 32, 36)
            elif style == "emoji":
                pil_roi = Image.new("RGBA", (x2 - x1, y2 - y1), (0, 0, 0, 0))
                draw = ImageDraw.Draw(pil_roi)
                rw, rh = x2 - x1, y2 - y1
                draw.ellipse([0, 0, rw - 1, rh - 1], fill=(255, 209, 59, 255), outline=(204, 150, 20, 255), width=max(2, rw // 25))
                eye_r = max(2, rw // 12)
                draw.ellipse([int(rw * 0.28) - eye_r, int(rh * 0.34) - eye_r, int(rw * 0.28) + eye_r, int(rh * 0.34) + eye_r], fill=(40, 30, 20, 255))
                draw.ellipse([int(rw * 0.72) - eye_r, int(rh * 0.34) - eye_r, int(rw * 0.72) + eye_r, int(rh * 0.34) + eye_r], fill=(40, 30, 20, 255))
                draw.arc([int(rw * 0.28), int(rh * 0.45), int(rw * 0.72), int(rh * 0.78)], start=15, end=165, fill=(40, 30, 20, 255), width=max(2, rw // 20))
                bg_pil = Image.fromarray(cv2.cvtColor(roi, cv2.COLOR_BGR2RGB)).convert("RGBA")
                bg_pil.alpha_composite(pil_roi)
                img[y1:y2, x1:x2] = cv2.cvtColor(np.array(bg_pil.convert("RGB")), cv2.COLOR_RGB2BGR)
            else:
                k = max(5, int(strength) * 2 + 1)
                if k % 2 == 0:
                    k += 1
                img[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (k, k), 0)

        return _imwrite_unicode(Path(output_path), img)

    def detect_and_blur_faces(
        self,
        image_path: Path,
        output_path: Path,
        face_detector: 'FaceDetector',
        *,
        style: str = "gaussian",
        strength: int = 25,
        expand_ratio: float = 0.15,
        conf_threshold: float = 0.5,
    ) -> dict[str, Any]:
        """自动检测人脸并打码。"""
        img = _imread_unicode(Path(image_path))
        results = face_detector.detect(img)
        boxes: list[tuple[int, int, int, int]] = []
        for res in results:
            if getattr(res, "confidence", 1.0) >= conf_threshold:
                x, y, w, h = res.rectangle
                boxes.append((int(round(x)), int(round(y)), int(round(w)), int(round(h))))

        out = self.blur_regions(
            image_path,
            output_path,
            boxes,
            style=style,
            strength=strength,
            expand_ratio=expand_ratio,
        )
        return {
            "output_path": str(out),
            "faces_found": len(boxes),
            "boxes": [list(b) for b in boxes],
        }

    def decode_qrcodes(self, image_path: Path) -> list[dict[str, Any]]:
        """批量识别单张图片中的所有二维码，带多尺度与阈值兜底。"""
        img = _imread_unicode(Path(image_path))
        detector = cv2.QRCodeDetector()
        candidates: list[np.ndarray] = [img]

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        candidates.append(gray)
        if min(img.shape[:2]) < 600:
            candidates.append(cv2.resize(img, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC))
        thresh = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 8)
        candidates.append(thresh)

        seen_texts: set[str] = set()
        decoded_items: list[dict[str, Any]] = []

        for cand in candidates:
            try:
                ok_multi, texts, points, _ = detector.detectAndDecodeMulti(cand)
                if ok_multi and texts:
                    for idx, txt in enumerate(texts):
                        if txt and txt not in seen_texts:
                            seen_texts.add(txt)
                            pts = points[idx].tolist() if points is not None and idx < len(points) else []
                            decoded_items.append({"text": txt, "points": pts})
            except Exception:
                pass
            if not decoded_items:
                try:
                    txt, pts, _ = detector.detectAndDecode(cand)
                    if txt and txt not in seen_texts:
                        seen_texts.add(txt)
                        decoded_items.append({"text": txt, "points": pts.tolist() if pts is not None else []})
                except Exception:
                    pass
            if decoded_items:
                break

        return decoded_items

    def scan_document(
        self,
        image_path: Path,
        output_path: Path,
        *,
        auto_crop: bool = True,
        enhance_mode: str = "shadow_remove",
    ) -> dict[str, Any]:
        """文档拍照四点透视矫正 + 去阴影/黑白增强。"""
        img = _imread_unicode(Path(image_path))
        warped = img
        perspective_applied = False

        if auto_crop:
            h_orig, w_orig = img.shape[:2]
            ratio = 1.0
            proc = img
            if max(h_orig, w_orig) > 1000:
                ratio = max(h_orig, w_orig) / 1000.0
                proc = cv2.resize(img, (int(w_orig / ratio), int(h_orig / ratio)))

            gray = cv2.cvtColor(proc, cv2.COLOR_BGR2GRAY)
            blurred = cv2.GaussianBlur(gray, (5, 5), 0)
            edged = cv2.Canny(blurred, 50, 160)
            contours, _ = cv2.findContours(edged, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
            contours = sorted(contours, key=cv2.contourArea, reverse=True)[:5]

            min_area = proc.shape[0] * proc.shape[1] * 0.15
            for cnt in contours:
                if cv2.contourArea(cnt) < min_area:
                    continue
                peri = cv2.arcLength(cnt, True)
                approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
                if len(approx) == 4:
                    pts = approx.reshape(4, 2).astype("float32") * ratio
                    rect = _order_quad_points(pts)
                    (tl, tr, br, bl) = rect
                    width_a = np.linalg.norm(br - bl)
                    width_b = np.linalg.norm(tr - tl)
                    max_w = max(1, int(max(width_a, width_b)))
                    height_a = np.linalg.norm(tr - br)
                    height_b = np.linalg.norm(tl - bl)
                    max_h = max(1, int(max(height_a, height_b)))
                    dst = np.array([[0, 0], [max_w - 1, 0], [max_w - 1, max_h - 1], [0, max_h - 1]], dtype="float32")
                    mat = cv2.getPerspectiveTransform(rect, dst)
                    warped = cv2.warpPerspective(img, mat, (max_w, max_h))
                    perspective_applied = True
                    break

        if enhance_mode == "shadow_remove":
            planes = cv2.split(warped)
            out_planes = []
            kernel = np.ones((7, 7), np.uint8)
            for plane in planes:
                dilated = cv2.dilate(plane, kernel)
                bg = cv2.medianBlur(dilated, 21)
                diff = 255 - cv2.absdiff(plane, bg)
                norm = cv2.normalize(diff, None, alpha=0, beta=255, norm_type=cv2.NORM_MINMAX)
                out_planes.append(norm)
            result = cv2.merge(out_planes)
        elif enhance_mode == "bw_scan":
            gray_w = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)
            result = cv2.adaptiveThreshold(
                gray_w, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 25, 11
            )
        elif enhance_mode == "gray_clahe":
            gray_w = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            result = clahe.apply(gray_w)
        else:
            result = warped

        out = _imwrite_unicode(Path(output_path), result)
        return {
            "output_path": str(out),
            "perspective_applied": perspective_applied,
            "width": int(result.shape[1]),
            "height": int(result.shape[0]),
        }

    def generate_app_icons(
        self,
        image_path: Path,
        output_dir: Path,
        *,
        targets: tuple[str, ...] = ("ico", "icns", "png_pack"),
        corner_radius_ratio: float = 0.0,
        padding_ratio: float = 0.0,
    ) -> list[Path]:
        """将源图片生成 .ico / .icns / 多尺寸 PNG App 图标包。"""
        src = Path(image_path)
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        with Image.open(src) as orig:
            rgba = orig.convert("RGBA")

        base_size = 1024
        canvas = Image.new("RGBA", (base_size, base_size), (0, 0, 0, 0))
        inner_size = max(64, int(base_size * (1.0 - 2.0 * max(0.0, min(0.35, padding_ratio)))))

        w, h = rgba.size
        scale = min(inner_size / max(1, w), inner_size / max(1, h))
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
        canvas.alpha_composite(resized, dest=((base_size - nw) // 2, (base_size - nh) // 2))

        if corner_radius_ratio > 0:
            radius = int(base_size * min(0.5, corner_radius_ratio))
            mask = Image.new("L", (base_size, base_size), 0)
            draw = ImageDraw.Draw(mask)
            draw.rounded_rectangle([0, 0, base_size - 1, base_size - 1], radius=radius, fill=255)
            alpha = canvas.split()[3]
            combined = Image.fromarray(np.minimum(np.array(alpha), np.array(mask)))
            canvas.putalpha(combined)

        outputs: list[Path] = []
        target_set = {t.lower().strip() for t in targets}

        if "ico" in target_set:
            ico_path = out_dir / f"{src.stem}.ico"
            canvas.save(str(ico_path), format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
            outputs.append(ico_path)

        if "icns" in target_set:
            icns_path = out_dir / f"{src.stem}.icns"
            canvas.save(str(icns_path), format="ICNS")
            outputs.append(icns_path)

        if "png_pack" in target_set:
            png_dir = out_dir / "png_icons"
            png_dir.mkdir(parents=True, exist_ok=True)
            for size in (16, 32, 48, 64, 128, 180, 192, 256, 512):
                out_png = png_dir / f"icon_{size}x{size}.png"
                canvas.resize((size, size), Image.Resampling.LANCZOS).save(str(out_png), format="PNG")
                outputs.append(out_png)

        return outputs

    def beautify_screenshot(
        self,
        image_path: Path,
        output_path: Path,
        *,
        gradient: str = "sunset",
        custom_bg: str = "",
        padding: int = 64,
        corner_radius: int = 16,
        shadow_blur: int = 28,
        shadow_opacity: int = 110,
        window_controls: bool = True,
        aspect_ratio: str = "auto",
    ) -> Path:
        """为截图添加渐变背景、macOS 标题栏、圆角与柔和阴影。"""
        with Image.open(Path(image_path)) as orig:
            shot = orig.convert("RGBA")

        if window_controls:
            bar_h = 34
            framed = Image.new("RGBA", (shot.width, shot.height + bar_h), (245, 246, 248, 255))
            draw_bar = ImageDraw.Draw(framed)
            draw_bar.line([(0, bar_h - 1), (shot.width, bar_h - 1)], fill=(224, 226, 230, 255), width=1)
            for idx, dot_color in enumerate(((255, 95, 86, 255), (255, 189, 46, 255), (39, 201, 63, 255))):
                cx = 18 + idx * 20
                cy = bar_h // 2
                draw_bar.ellipse([cx - 6, cy - 6, cx + 6, cy + 6], fill=dot_color)
            framed.alpha_composite(shot, dest=(0, bar_h))
            shot = framed

        if corner_radius > 0:
            mask = Image.new("L", shot.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, shot.width - 1, shot.height - 1], radius=corner_radius, fill=255)
            shot.putalpha(mask)

        pad = max(16, int(padding))
        canvas_w = shot.width + pad * 2
        canvas_h = shot.height + pad * 2

        if aspect_ratio != "auto" and ":" in aspect_ratio:
            try:
                rw, rh = [float(x) for x in aspect_ratio.split(":", 1)]
                target_r = rw / max(0.1, rh)
                cur_r = canvas_w / max(1, canvas_h)
                if cur_r < target_r:
                    canvas_w = int(round(canvas_h * target_r))
                else:
                    canvas_h = int(round(canvas_w / target_r))
            except ValueError:
                pass

        # 创建线性渐变背景
        if custom_bg.strip():
            c1 = c2 = _hex_to_rgb(custom_bg, (30, 41, 59))
        else:
            g1, g2 = GRADIENT_PRESETS.get(gradient, GRADIENT_PRESETS["sunset"])
            c1, c2 = _hex_to_rgb(g1), _hex_to_rgb(g2)

        xs = np.linspace(0.0, 1.0, canvas_w, dtype=np.float32)[None, :]
        ys = np.linspace(0.0, 1.0, canvas_h, dtype=np.float32)[:, None]
        t = ((xs + ys) * 0.5)[..., None]
        arr = (
            np.array(c1, dtype=np.float32)[None, None, :] * (1.0 - t)
            + np.array(c2, dtype=np.float32)[None, None, :] * t
        ).clip(0, 255).astype(np.uint8)
        bg = Image.fromarray(arr, mode="RGB").convert("RGBA")

        dest_x = (canvas_w - shot.width) // 2
        dest_y = (canvas_h - shot.height) // 2

        if shadow_blur > 0 and shadow_opacity > 0:
            shadow_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
            shadow_shape = Image.new("RGBA", shot.size, (15, 23, 42, min(255, int(shadow_opacity))))
            shadow_shape.putalpha(
                shot.split()[3].point(lambda a: int(a * min(255, int(shadow_opacity)) / 255))
            )
            shadow_layer.paste(shadow_shape, (dest_x, dest_y + max(4, shadow_blur // 3)))
            shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=shadow_blur))
            bg = Image.alpha_composite(bg, shadow_layer)

        bg.alpha_composite(shot, dest=(dest_x, dest_y))
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.suffix.lower() in (".jpg", ".jpeg"):
            bg.convert("RGB").save(str(out), quality=95)
        else:
            bg.save(str(out), format="PNG")
        return out

    @staticmethod
    def compute_dhash(image_path: Path, hash_size: int = 8) -> int:
        """计算图片 64-bit 差异感知哈希 (dHash)。"""
        with Image.open(Path(image_path)) as im:
            gray = im.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
            arr = np.asarray(gray, dtype=np.int16)
        diff = arr[:, 1:] > arr[:, :-1]
        bits = 0
        for val in diff.flatten():
            bits = (bits << 1) | int(bool(val))
        return bits

    @staticmethod
    def hamming_distance(h1: int, h2: int) -> int:
        return (h1 ^ h2).bit_count()

    def find_similar_images(
        self,
        paths: list[Path],
        *,
        max_distance: int = 6,
    ) -> list[dict[str, Any]]:
        """扫描一组图片并按视觉相似度（dHash 汉明距离）聚类分组。"""
        entries: list[dict[str, Any]] = []
        for p in paths:
            path = Path(p)
            if not path.is_file():
                continue
            try:
                dhash = self.compute_dhash(path)
                sha = hashlib.sha256(path.read_bytes()).hexdigest()
                with Image.open(path) as im:
                    w, h = im.size
                entries.append({
                    "path": str(path),
                    "name": path.name,
                    "size_bytes": path.stat().st_size,
                    "width": w,
                    "height": h,
                    "dhash": dhash,
                    "sha256": sha,
                })
            except Exception:
                continue

        n = len(entries)
        visited = [False] * n
        groups: list[dict[str, Any]] = []

        for i in range(n):
            if visited[i]:
                continue
            visited[i] = True
            cluster = [entries[i]]
            for j in range(i + 1, n):
                if visited[j]:
                    continue
                if entries[i]["sha256"] == entries[j]["sha256"] or (
                    self.hamming_distance(entries[i]["dhash"], entries[j]["dhash"]) <= max_distance
                ):
                    visited[j] = True
                    cluster.append(entries[j])
            if len(cluster) > 1:
                # 按分辨率降序、体积降序排列，默认推荐保留第一张
                cluster.sort(key=lambda x: (x["width"] * x["height"], x["size_bytes"]), reverse=True)
                exact = len({c["sha256"] for c in cluster}) == 1
                groups.append({
                    "exact": exact,
                    "count": len(cluster),
                    "items": [
                        {
                            "path": c["path"],
                            "name": c["name"],
                            "size_bytes": c["size_bytes"],
                            "width": c["width"],
                            "height": c["height"],
                        }
                        for c in cluster
                    ],
                })
        return groups
