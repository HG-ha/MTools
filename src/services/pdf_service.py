# -*- coding: utf-8 -*-
"""纯 Python PDF 处理服务模块。

基于 pypdf + Pillow + cryptography，支持合并、拆分、页面删除/旋转、加密/解密、
添加水印、提取文本与内嵌图片、多图转 PDF 等功能。
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Optional


def parse_page_ranges(spec: str, total_pages: int) -> list[int]:
    """解析 1-based 页码范围表达式（如 "1-3, 5, 7-9"）为 0-based 页码索引列表。"""
    if total_pages <= 0:
        raise ValueError("PDF 没有可用页面")
    text = (spec or "").strip()
    if not text:
        return list(range(total_pages))

    indices: list[int] = []
    seen: set[int] = set()
    for raw_part in text.replace("，", ",").split(","):
        part = raw_part.strip()
        if not part:
            continue
        if "-" in part:
            bounds = part.split("-", 1)
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError(f"无效的页码范围: {part}")
            start = int(bounds[0].strip())
            end = int(bounds[1].strip())
            if start < 1 or end < 1 or start > total_pages or end > total_pages:
                raise ValueError(f"页码超出范围 (1-{total_pages}): {part}")
            step = 1 if start <= end else -1
            for page_no in range(start, end + step, step):
                idx = page_no - 1
                if idx not in seen:
                    seen.add(idx)
                    indices.append(idx)
        else:
            if not part.isdigit():
                raise ValueError(f"无效的页码: {part}")
            page_no = int(part)
            if page_no < 1 or page_no > total_pages:
                raise ValueError(f"页码超出范围 (1-{total_pages}): {page_no}")
            idx = page_no - 1
            if idx not in seen:
                seen.add(idx)
                indices.append(idx)

    if not indices:
        raise ValueError("未解析到有效页码")
    return indices


class PdfService:
    """纯 Python PDF 工具服务。"""

    @staticmethod
    def _open_reader(pdf_path: Path, password: str = ""):
        from pypdf import PdfReader

        path = Path(pdf_path)
        if not path.is_file():
            raise FileNotFoundError(f"PDF 文件不存在: {path}")
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            if not password:
                # 尝试空密码
                res = reader.decrypt("")
                if res == 0:
                    raise ValueError("PDF 已加密，请提供密码")
            else:
                res = reader.decrypt(password)
                if res == 0:
                    raise ValueError("PDF 密码错误")
        return reader

    def get_info(self, pdf_path: Path, password: str = "") -> dict[str, Any]:
        """获取 PDF 页数、加密状态、元数据和文件大小。"""
        from pypdf import PdfReader

        path = Path(pdf_path)
        if not path.is_file():
            raise FileNotFoundError(f"PDF 文件不存在: {path}")
        reader = PdfReader(str(path))
        encrypted = bool(reader.is_encrypted)
        if encrypted:
            try:
                if password:
                    reader.decrypt(password)
                else:
                    reader.decrypt("")
            except Exception:
                pass
        meta: dict[str, str] = {}
        try:
            raw_meta = reader.metadata or {}
            for k, v in raw_meta.items():
                meta[str(k).lstrip("/")] = str(v)
        except Exception:
            pass
        page_count = 0
        try:
            page_count = len(reader.pages)
        except Exception:
            page_count = 0
        return {
            "path": str(path),
            "name": path.name,
            "size_bytes": path.stat().st_size,
            "page_count": page_count,
            "is_encrypted": encrypted,
            "metadata": meta,
        }

    def merge(self, input_paths: list[Path], output_path: Path) -> Path:
        """按顺序合并多个 PDF 文件。"""
        from pypdf import PdfWriter

        if len(input_paths) < 2:
            raise ValueError("合并 PDF 至少需要 2 个文件")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        writer = PdfWriter()
        for src in input_paths:
            reader = self._open_reader(Path(src))
            for page in reader.pages:
                writer.add_page(page)

        with open(out, "wb") as f:
            writer.write(f)
        return out

    def split(
        self,
        input_path: Path,
        output_dir: Path,
        *,
        page_ranges: str = "",
        every_n: int = 0,
    ) -> list[Path]:
        """拆分 PDF：支持按页码范围提取为单个文件，或每 N 页拆分为多个文件。"""
        from pypdf import PdfWriter

        src = Path(input_path)
        reader = self._open_reader(src)
        total = len(reader.pages)
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        outputs: list[Path] = []

        if page_ranges.strip():
            indices = parse_page_ranges(page_ranges, total)
            writer = PdfWriter()
            for idx in indices:
                writer.add_page(reader.pages[idx])
            out = out_dir / f"{src.stem}_extracted.pdf"
            with open(out, "wb") as f:
                writer.write(f)
            outputs.append(out)
            return outputs

        step = every_n if every_n and every_n > 0 else 1
        part = 1
        for start in range(0, total, step):
            writer = PdfWriter()
            end = min(start + step, total)
            for idx in range(start, end):
                writer.add_page(reader.pages[idx])
            if step == 1:
                name = f"{src.stem}_page_{start + 1:03d}.pdf"
            else:
                name = f"{src.stem}_part_{part:03d}_{start + 1}-{end}.pdf"
            out = out_dir / name
            with open(out, "wb") as f:
                writer.write(f)
            outputs.append(out)
            part += 1
        return outputs

    def rotate_pages(
        self,
        input_path: Path,
        output_path: Path,
        *,
        angle: int = 90,
        page_ranges: str = "",
    ) -> Path:
        """顺时针旋转指定页（90 / 180 / 270）。"""
        from pypdf import PdfWriter

        if angle % 90 != 0:
            raise ValueError("旋转角度必须是 90 的倍数（90 / 180 / 270）")
        reader = self._open_reader(Path(input_path))
        total = len(reader.pages)
        targets = set(parse_page_ranges(page_ranges, total)) if page_ranges.strip() else set(range(total))

        writer = PdfWriter()
        for idx, page in enumerate(reader.pages):
            added = writer.add_page(page)
            if idx in targets:
                added.rotate(angle)

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as f:
            writer.write(f)
        return out

    def delete_pages(
        self,
        input_path: Path,
        output_path: Path,
        page_ranges: str,
    ) -> Path:
        """删除指定页码并保存剩余页面。"""
        from pypdf import PdfWriter

        if not (page_ranges or "").strip():
            raise ValueError("请指定要删除的页码范围，例如 1, 3-5")
        reader = self._open_reader(Path(input_path))
        total = len(reader.pages)
        to_delete = set(parse_page_ranges(page_ranges, total))
        kept = [idx for idx in range(total) if idx not in to_delete]
        if not kept:
            raise ValueError("不能删除全部页面，至少需保留 1 页")

        writer = PdfWriter()
        for idx in kept:
            writer.add_page(reader.pages[idx])

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as f:
            writer.write(f)
        return out

    def encrypt(
        self,
        input_path: Path,
        output_path: Path,
        user_password: str,
        owner_password: str = "",
    ) -> Path:
        """使用 AES-256 为 PDF 加密。"""
        from pypdf import PdfWriter

        if not user_password:
            raise ValueError("请输入加密密码")
        reader = self._open_reader(Path(input_path))
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        writer.encrypt(
            user_password=user_password,
            owner_password=owner_password or user_password,
            algorithm="AES-256",
        )
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as f:
            writer.write(f)
        return out

    def decrypt(
        self,
        input_path: Path,
        output_path: Path,
        password: str,
    ) -> Path:
        """使用给定密码解密 PDF。"""
        from pypdf import PdfWriter

        reader = self._open_reader(Path(input_path), password=password)
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as f:
            writer.write(f)
        return out

    def extract_text(
        self,
        input_path: Path,
        *,
        page_ranges: str = "",
        password: str = "",
    ) -> dict[str, Any]:
        """提取 PDF 文本内容。"""
        reader = self._open_reader(Path(input_path), password=password)
        total = len(reader.pages)
        indices = parse_page_ranges(page_ranges, total) if page_ranges.strip() else list(range(total))
        pages: list[dict[str, Any]] = []
        chunks: list[str] = []
        for idx in indices:
            txt = reader.pages[idx].extract_text() or ""
            pages.append({"page": idx + 1, "text": txt})
            chunks.append(f"--- 第 {idx + 1} 页 ---\n{txt}")
        return {
            "page_count": len(indices),
            "total_pages": total,
            "pages": pages,
            "text": "\n\n".join(chunks),
        }

    def extract_images(
        self,
        input_path: Path,
        output_dir: Path,
        password: str = "",
    ) -> list[Path]:
        """提取 PDF 内嵌图片资源。"""
        src = Path(input_path)
        reader = self._open_reader(src, password=password)
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        extracted: list[Path] = []
        for page_idx, page in enumerate(reader.pages, start=1):
            images = getattr(page, "images", []) or []
            for img_idx, image_file in enumerate(images, start=1):
                raw_name = getattr(image_file, "name", f"img_{img_idx}.png") or f"img_{img_idx}.png"
                suffix = Path(raw_name).suffix or ".png"
                target = out_dir / f"{src.stem}_p{page_idx:03d}_{img_idx:02d}{suffix}"
                target.write_bytes(image_file.data)
                extracted.append(target)
        return extracted

    def add_watermark(
        self,
        input_path: Path,
        output_path: Path,
        text: str,
        *,
        opacity: float = 0.25,
        angle: int = 35,
        font_size: int = 40,
        color: str = "#888888",
    ) -> Path:
        """为每页 PDF 叠加半透明文字水印（纯 Pillow 生成水印页 + pypdf 合并）。"""
        from PIL import Image, ImageDraw, ImageFont
        from pypdf import PdfReader, PdfWriter

        wm_text = (text or "").strip()
        if not wm_text:
            raise ValueError("水印文本不能为空")

        reader = self._open_reader(Path(input_path))
        writer = PdfWriter()
        alpha = max(10, min(255, int(opacity * 255)))
        rgb = self._parse_hex_rgb(color)

        font = self._load_watermark_font(max(12, int(font_size)))
        cache: dict[tuple[int, int], Any] = {}

        for page in reader.pages:
            box = page.mediabox
            w_pt = max(100, int(round(float(box.width))))
            h_pt = max(100, int(round(float(box.height))))
            key = (w_pt, h_pt)
            if key not in cache:
                wm_img = Image.new("RGBA", (w_pt, h_pt), (255, 255, 255, 0))
                stamp_w = max(w_pt, h_pt)
                txt_layer = Image.new("RGBA", (stamp_w, stamp_w), (0, 0, 0, 0))
                draw = ImageDraw.Draw(txt_layer)
                bbox = draw.textbbox((0, 0), wm_text, font=font)
                tw = max(40, bbox[2] - bbox[0])
                th = max(20, bbox[3] - bbox[1])
                step_x = tw + 120
                step_y = th + 120
                for y in range(0, stamp_w, step_y):
                    for x in range(0, stamp_w, step_x):
                        draw.text((x, y), wm_text, font=font, fill=(*rgb, alpha))
                rotated = txt_layer.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False)
                offset_x = (w_pt - stamp_w) // 2
                offset_y = (h_pt - stamp_w) // 2
                wm_img.alpha_composite(rotated, dest=(offset_x, offset_y))

                # 合成白底后再用 multiply-like 或作为透明叠加 PDF（保留透明像素：仅绘制半透明图转 PDF）
                # Pillow 保存 RGBA 为 PDF 会丢 alpha；用白色融合淡化后设为较低不透明度或直接叠在浅色层
                bg = Image.new("RGB", (w_pt, h_pt), (255, 255, 255))
                composed = Image.alpha_composite(bg.convert("RGBA"), wm_img).convert("RGB")
                buf = io.BytesIO()
                composed.save(buf, format="PDF", resolution=72.0)
                buf.seek(0)
                cache[key] = PdfReader(buf).pages[0]

            # 使用 over=False 将水印置于底图，或对仅前景水印页面直接 merge_page
            # 注意：composed 带白底时，放在底层(over=False)不会遮挡正文文字
            added = writer.add_page(page)
            added.merge_page(cache[key], over=False)

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as f:
            writer.write(f)
        return out

    def images_to_pdf(self, image_paths: list[Path], output_path: Path) -> Path:
        """将多张图片合成为一个 PDF 文件。"""
        from PIL import Image

        if not image_paths:
            raise ValueError("请至少选择 1 张图片")
        rgb_images: list[Image.Image] = []
        try:
            for p in image_paths:
                img = Image.open(Path(p))
                if img.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    rgba = img.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[3])
                    rgb_images.append(bg)
                elif img.mode != "RGB":
                    rgb_images.append(img.convert("RGB"))
                else:
                    rgb_images.append(img.copy())
                img.close()

            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            first, rest = rgb_images[0], rgb_images[1:]
            first.save(str(out), "PDF", resolution=150.0, save_all=True, append_images=rest)
            return out
        finally:
            for im in rgb_images:
                try:
                    im.close()
                except Exception:
                    pass

    @staticmethod
    def _parse_hex_rgb(color: str) -> tuple[int, int, int]:
        raw = (color or "#888888").strip().lstrip("#")
        if len(raw) == 3:
            raw = "".join(c * 2 for c in raw)
        if len(raw) != 6:
            return (136, 136, 136)
        try:
            return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
        except ValueError:
            return (136, 136, 136)

    @staticmethod
    def _load_watermark_font(size: int):
        from PIL import ImageFont

        candidates = [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
        for cand in candidates:
            if Path(cand).exists():
                try:
                    return ImageFont.truetype(cand, size=size)
                except Exception:
                    continue
        return ImageFont.load_default()

    # ═══════════════════════════════════════════════════════════════
    #  页面渲染、双层可搜索 OCR PDF、压缩、签章生成与盖章、文档对比
    # ═══════════════════════════════════════════════════════════════

    def render_pages_to_images(
        self,
        pdf_path: Path | str,
        *,
        dpi: int = 144,
        max_pages: int = 30,
        page_indices: Optional[list[int]] = None,
        password: str = "",
    ) -> list[Any]:
        """将 PDF 页面渲染为 PIL RGB 图像列表。

        渲染优先级：
        1. macOS 原生 PyObjC `Quartz.CGPDFDocumentCreateWithURL` 高速矢量光栅化
        2. 外部 CLI 工具（`pdftoppm` / `mutool` / `gs`）
        3. 纯 Python 回退：通过 `pypdf` 提取每页内嵌位图（适用于扫描件）
        """
        import shutil
        import subprocess
        import sys
        import tempfile
        from PIL import Image

        src = Path(pdf_path)
        if not src.is_file():
            raise FileNotFoundError(f"PDF 文件不存在: {src}")

        reader = self._open_reader(src, password=password)
        total = len(reader.pages)
        if total <= 0:
            return []

        if page_indices is not None:
            targets = [int(i) for i in page_indices if 0 <= int(i) < total][: max(1, int(max_pages))]
        else:
            targets = list(range(min(total, max(1, int(max_pages)))))

        if not targets:
            return []

        dpi_val = max(36, min(400, int(dpi)))
        scale = dpi_val / 72.0

        # 1. macOS Quartz 原生渲染
        if sys.platform == "darwin":
            try:
                from Foundation import NSURL
                from Quartz import (
                    CGBitmapContextCreate,
                    CGBitmapContextCreateImage,
                    CGColorSpaceCreateDeviceRGB,
                    CGContextConcatCTM,
                    CGContextDrawPDFPage,
                    CGContextFillRect,
                    CGContextScaleCTM,
                    CGContextSetRGBFillColor,
                    CGPDFDocumentCreateWithURL,
                    CGPDFDocumentGetPage,
                    CGPDFDocumentIsEncrypted,
                    CGPDFDocumentUnlockWithPassword,
                    CGPDFPageGetBoxRect,
                    CGPDFPageGetDrawingTransform,
                    CGRectMake,
                    kCGImageAlphaPremultipliedLast,
                    kCGPDFMediaBox,
                )
                from AppKit import NSBitmapImageRep, NSPNGFileType
                from Foundation import NSDictionary

                ns_url = NSURL.fileURLWithPath_(str(src.resolve()))
                cg_doc = CGPDFDocumentCreateWithURL(ns_url)
                if cg_doc is not None:
                    if CGPDFDocumentIsEncrypted(cg_doc):
                        CGPDFDocumentUnlockWithPassword(cg_doc, (password or "").encode("utf-8"))
                    rendered: list[Image.Image] = []
                    cs = CGColorSpaceCreateDeviceRGB()
                    for idx in targets:
                        page = CGPDFDocumentGetPage(cg_doc, idx + 1)
                        if page is None:
                            continue
                        media_box = CGPDFPageGetBoxRect(page, kCGPDFMediaBox)
                        pw = max(16.0, float(media_box.size.width))
                        ph = max(16.0, float(media_box.size.height))
                        # 尊重页面自身 Rotate 属性
                        rot = 0
                        try:
                            rot = int(reader.pages[idx].get("/Rotate", 0) or 0) % 360
                        except Exception:
                            rot = 0
                        if rot in (90, 270):
                            out_w = max(16, int(round(ph * scale)))
                            out_h = max(16, int(round(pw * scale)))
                        else:
                            out_w = max(16, int(round(pw * scale)))
                            out_h = max(16, int(round(ph * scale)))

                        ctx = CGBitmapContextCreate(
                            None, out_w, out_h, 8, out_w * 4, cs, kCGImageAlphaPremultipliedLast
                        )
                        if ctx is None:
                            continue
                        CGContextSetRGBFillColor(ctx, 1.0, 1.0, 1.0, 1.0)
                        CGContextFillRect(ctx, CGRectMake(0, 0, out_w, out_h))
                        CGContextScaleCTM(ctx, scale, scale)
                        target_rect = CGRectMake(0, 0, ph if rot in (90, 270) else pw, pw if rot in (90, 270) else ph)
                        xform = CGPDFPageGetDrawingTransform(page, kCGPDFMediaBox, target_rect, 0, True)
                        CGContextConcatCTM(ctx, xform)
                        CGContextDrawPDFPage(ctx, page)
                        cg_img = CGBitmapContextCreateImage(ctx)
                        if cg_img is None:
                            continue
                        rep = NSBitmapImageRep.alloc().initWithCGImage_(cg_img)
                        png_data = rep.representationUsingType_properties_(NSPNGFileType, NSDictionary.dictionary())
                        if png_data:
                            with Image.open(io.BytesIO(bytes(png_data))) as im:
                                rendered.append(im.convert("RGB").copy())
                    if rendered:
                        return rendered
            except Exception:
                pass

        # 2. CLI 工具回退：pdftoppm / mutool / gs
        cflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        with tempfile.TemporaryDirectory(prefix="mtools_pdf_render_") as tmp_dir:
            tmp_p = Path(tmp_dir)
            pdftoppm = shutil.which("pdftoppm")
            if pdftoppm:
                try:
                    imgs_out: list[Image.Image] = []
                    for idx in targets:
                        prefix = tmp_p / f"pg_{idx + 1}"
                        cmd = [pdftoppm, "-png", "-r", str(dpi_val), "-f", str(idx + 1), "-l", str(idx + 1)]
                        if password:
                            cmd.extend(["-upw", password])
                        cmd.extend([str(src), str(prefix)])
                        subprocess.run(cmd, capture_output=True, timeout=30, check=False, creationflags=cflags)
                        matches = sorted(tmp_p.glob(f"pg_{idx + 1}*.png"))
                        if matches:
                            with Image.open(matches[0]) as im:
                                imgs_out.append(im.convert("RGB").copy())
                    if imgs_out:
                        return imgs_out
                except Exception:
                    pass

            mutool = shutil.which("mutool")
            if mutool:
                try:
                    imgs_out = []
                    for idx in targets:
                        out_png = tmp_p / f"mu_{idx + 1}.png"
                        cmd = [mutool, "draw", "-q", "-r", str(dpi_val), "-o", str(out_png)]
                        if password:
                            cmd.extend(["-p", password])
                        cmd.extend([str(src), str(idx + 1)])
                        subprocess.run(cmd, capture_output=True, timeout=30, check=False, creationflags=cflags)
                        if out_png.is_file():
                            with Image.open(out_png) as im:
                                imgs_out.append(im.convert("RGB").copy())
                    if imgs_out:
                        return imgs_out
                except Exception:
                    pass

            gs = shutil.which("gs")
            if gs:
                try:
                    imgs_out = []
                    for idx in targets:
                        out_png = tmp_p / f"gs_{idx + 1}.png"
                        cmd = [
                            gs, "-q", "-dNOPAUSE", "-dBATCH", "-sDEVICE=png16m",
                            f"-r{dpi_val}", f"-dFirstPage={idx + 1}", f"-dLastPage={idx + 1}",
                            f"-sOutputFile={out_png}",
                        ]
                        if password:
                            cmd.append(f"-sPDFPassword={password}")
                        cmd.append(str(src))
                        subprocess.run(cmd, capture_output=True, timeout=30, check=False, creationflags=cflags)
                        if out_png.is_file():
                            with Image.open(out_png) as im:
                                imgs_out.append(im.convert("RGB").copy())
                    if imgs_out:
                        return imgs_out
                except Exception:
                    pass

        # 3. 纯 pypdf 扫描件位图提取回退
        fallback_imgs: list[Image.Image] = []
        for idx in targets:
            page = reader.pages[idx]
            page_img: Optional[Image.Image] = None
            raw_imgs = getattr(page, "images", None) or []
            best_area = 0
            for image_file in raw_imgs:
                try:
                    with Image.open(io.BytesIO(image_file.data)) as im:
                        area = im.width * im.height
                        if area > best_area:
                            best_area = area
                            page_img = im.convert("RGB").copy()
                except Exception:
                    continue
            if page_img is None:
                box = page.mediabox
                w_px = max(64, int(round(float(box.width) * scale)))
                h_px = max(64, int(round(float(box.height) * scale)))
                page_img = Image.new("RGB", (w_px, h_px), (255, 255, 255))
            fallback_imgs.append(page_img)
        return fallback_imgs

    @staticmethod
    def _build_tounicode_cmap(cid_to_char: dict[int, str]) -> bytes:
        header = (
            "/CIDInit /ProcSet findresource begin\n"
            "12 dict begin\n"
            "begincmap\n"
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
            "/CMapName /Adobe-Identity-UCS def\n"
            "/CMapType 2 def\n"
            "1 begincodespacerange\n"
            "<0000> <FFFF>\n"
            "endcodespacerange\n"
        )
        entries = [
            f"<{cid:04X}> <{ch.encode('utf-16-be').hex().upper()}>"
            for cid, ch in sorted(cid_to_char.items())
        ]
        chunks: list[str] = []
        for i in range(0, len(entries), 100):
            batch = entries[i : i + 100]
            chunks.append(f"{len(batch)} beginbfchar\n" + "\n".join(batch) + "\nendbfchar\n")
        footer = "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n"
        return (header + "".join(chunks) + footer).encode("ascii")

    @staticmethod
    def _escape_pdf_ascii(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def ocr_to_searchable_pdf(
        self,
        input_path: Path | str,
        output_path: Path | str,
        ocr_fn,
        *,
        dpi: int = 144,
        password: str = "",
        progress_callback=None,
    ) -> dict[str, Any]:
        """将扫描 PDF 转为双层可搜索 PDF（不可见 `3 Tr` 文本层兼容中英文复制与搜索），并输出同名 `.txt`。"""
        from pypdf import PdfWriter
        from pypdf.generic import (
            ArrayObject,
            DecodedStreamObject,
            DictionaryObject,
            EncodedStreamObject,
            NameObject,
            NumberObject,
        )

        src = Path(input_path)
        page_images = self.render_pages_to_images(src, dpi=dpi, max_pages=200, password=password)
        if not page_images:
            raise ValueError("未能从 PDF 中渲染出任何页面")

        dpi_val = max(36, int(dpi))
        writer = PdfWriter()

        # 收集全部页的 OCR 结果与全局 Unicode -> CID 映射表
        char_to_cid: dict[str, int] = {}
        cid_to_char: dict[int, str] = {}
        page_ocr_data: list[list[tuple[Any, str, float]]] = []
        all_text_pages: list[str] = []
        total_lines = 0

        for idx, pil_img in enumerate(page_images):
            if callable(progress_callback):
                progress_callback(idx, len(page_images), f"正在 OCR 第 {idx + 1}/{len(page_images)} 页…")
            raw_res = ocr_fn(pil_img) or []
            norm_items: list[tuple[Any, str, float]] = []
            page_lines: list[str] = []
            for item in raw_res:
                if not isinstance(item, (tuple, list)) or len(item) < 2:
                    continue
                quad = item[0]
                txt = str(item[1] or "").strip()
                conf = float(item[2]) if len(item) >= 3 and item[2] is not None else 0.0
                if not txt or not quad:
                    continue
                norm_items.append((quad, txt, conf))
                page_lines.append(txt)
                total_lines += 1
                if not txt.isascii():
                    for ch in txt:
                        if ch not in char_to_cid and len(char_to_cid) < 65000:
                            cid = len(char_to_cid) + 1
                            char_to_cid[ch] = cid
                            cid_to_char[cid] = ch
            page_ocr_data.append(norm_items)
            all_text_pages.append("\n".join(page_lines))

        # 共享字体资源：/F1 Helvetica (纯 ASCII)，/F2 Type0 Identity-H + ToUnicode (中英文混排)
        f1_dict = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        })
        f1_ref = writer._add_object(f1_dict)

        f2_ref = None
        if cid_to_char:
            cmap_bytes = self._build_tounicode_cmap(cid_to_char)
            to_unicode_stream = DecodedStreamObject()
            to_unicode_stream.set_data(cmap_bytes)
            to_unicode_ref = writer._add_object(to_unicode_stream)

            # 按字符类型设置 CID 宽度（ASCII 500，宽字符 1000）
            widths_arr = ArrayObject()
            for cid, ch in sorted(cid_to_char.items()):
                w_val = 500 if ord(ch) < 128 else 1000
                widths_arr.append(NumberObject(cid))
                widths_arr.append(ArrayObject([NumberObject(w_val)]))

            font_desc = DictionaryObject({
                NameObject("/Type"): NameObject("/FontDescriptor"),
                NameObject("/FontName"): NameObject("/MToolsCJK"),
                NameObject("/Flags"): NumberObject(4),
                NameObject("/FontBBox"): ArrayObject([
                    NumberObject(0), NumberObject(-200), NumberObject(1000), NumberObject(900)
                ]),
                NameObject("/ItalicAngle"): NumberObject(0),
                NameObject("/Ascent"): NumberObject(880),
                NameObject("/Descent"): NumberObject(-120),
                NameObject("/CapHeight"): NumberObject(700),
                NameObject("/StemV"): NumberObject(80),
            })
            font_desc_ref = writer._add_object(font_desc)

            from pypdf.generic import create_string_object

            cid_font = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/CIDFontType0"),
                NameObject("/BaseFont"): NameObject("/MToolsCJK"),
                NameObject("/CIDSystemInfo"): DictionaryObject({
                    NameObject("/Registry"): create_string_object("Adobe"),
                    NameObject("/Ordering"): create_string_object("Identity"),
                    NameObject("/Supplement"): NumberObject(0),
                }),
                NameObject("/DW"): NumberObject(1000),
                NameObject("/W"): widths_arr,
                NameObject("/FontDescriptor"): font_desc_ref,
            })
            cid_font_ref = writer._add_object(cid_font)

            f2_dict = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type0"),
                NameObject("/BaseFont"): NameObject("/MToolsCJK"),
                NameObject("/Encoding"): NameObject("/Identity-H"),
                NameObject("/DescendantFonts"): ArrayObject([cid_font_ref]),
                NameObject("/ToUnicode"): to_unicode_ref,
            })
            f2_ref = writer._add_object(f2_dict)

        for pil_img, norm_items in zip(page_images, page_ocr_data):
            rgb = pil_img.convert("RGB")
            img_w, img_h = rgb.size
            w_pt = max(16.0, img_w * 72.0 / dpi_val)
            h_pt = max(16.0, img_h * 72.0 / dpi_val)
            sx = w_pt / float(max(1, img_w))
            sy = h_pt / float(max(1, img_h))

            # 嵌入 JPEG 页面底图
            jpg_buf = io.BytesIO()
            rgb.save(jpg_buf, format="JPEG", quality=88, optimize=True)
            img_stream = EncodedStreamObject()
            img_stream._data = jpg_buf.getvalue()
            img_stream[NameObject("/Type")] = NameObject("/XObject")
            img_stream[NameObject("/Subtype")] = NameObject("/Image")
            img_stream[NameObject("/Width")] = NumberObject(img_w)
            img_stream[NameObject("/Height")] = NumberObject(img_h)
            img_stream[NameObject("/ColorSpace")] = NameObject("/DeviceRGB")
            img_stream[NameObject("/BitsPerComponent")] = NumberObject(8)
            img_stream[NameObject("/Filter")] = NameObject("/DCTDecode")
            img_ref = writer._add_object(img_stream)

            # 构建双层内容流（底图 + 不可见 3 Tr 文本层）
            ops: list[str] = [f"q {w_pt:.2f} 0 0 {h_pt:.2f} 0 0 cm /Im0 Do Q"]
            for quad, txt, _conf in norm_items:
                try:
                    xs = [float(pt[0]) for pt in quad]
                    ys = [float(pt[1]) for pt in quad]
                except Exception:
                    continue
                x1, x2 = min(xs), max(xs)
                y1, y2 = min(ys), max(ys)
                bw_pt = max(2.0, (x2 - x1) * sx)
                bh_pt = max(4.0, (y2 - y1) * sy)
                pdf_x = max(0.0, x1 * sx)
                pdf_y = max(0.0, h_pt - y2 * sy + bh_pt * 0.14)
                fs = max(4.0, bh_pt * 0.88)

                if txt.isascii() or f2_ref is None:
                    est_w = max(1.0, len(txt) * fs * 0.55)
                    tz = max(30.0, min(350.0, 100.0 * bw_pt / est_w))
                    esc = self._escape_pdf_ascii(txt.encode("latin-1", "replace").decode("latin-1"))
                    ops.append(
                        f"BT /F1 {fs:.2f} Tf {tz:.1f} Tz 3 Tr 1 0 0 1 {pdf_x:.2f} {pdf_y:.2f} Tm ({esc}) Tj ET"
                    )
                else:
                    cid_hex = "".join(f"{char_to_cid.get(ch, 0):04X}" for ch in txt if ch in char_to_cid)
                    if not cid_hex:
                        continue
                    unit_w = sum(0.5 if ord(ch) < 128 else 1.0 for ch in txt if ch in char_to_cid)
                    est_w = max(1.0, unit_w * fs)
                    tz = max(30.0, min(350.0, 100.0 * bw_pt / est_w))
                    ops.append(
                        f"BT /F2 {fs:.2f} Tf {tz:.1f} Tz 3 Tr 1 0 0 1 {pdf_x:.2f} {pdf_y:.2f} Tm <{cid_hex}> Tj ET"
                    )

            content_stream = DecodedStreamObject()
            content_stream.set_data("\n".join(ops).encode("ascii"))
            content_ref = writer._add_object(content_stream)

            fonts_dict = DictionaryObject({NameObject("/F1"): f1_ref})
            if f2_ref is not None:
                fonts_dict[NameObject("/F2")] = f2_ref

            page = writer.add_blank_page(width=w_pt, height=h_pt)
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): img_ref}),
                NameObject("/Font"): fonts_dict,
            })
            page[NameObject("/Contents")] = content_ref

        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with open(out_p, "wb") as f:
            writer.write(f)

        full_text = "\n\n".join(
            f"--- 第 {i + 1} 页 ---\n{t}" for i, t in enumerate(all_text_pages)
        )
        from utils.file_utils import get_unique_path
        txt_p = get_unique_path(out_p.with_suffix(".txt"))
        txt_p.write_text(full_text, encoding="utf-8")

        if callable(progress_callback):
            progress_callback(len(page_images), len(page_images), "双层可搜索 PDF 生成完成")

        return {
            "output_path": str(out_p),
            "text_path": str(txt_p),
            "pages": len(page_images),
            "line_count": total_lines,
            "char_count": sum(len(t) for t in all_text_pages),
        }

    def compress_pdf(
        self,
        input_path: Path | str,
        output_path: Path | str,
        *,
        level: str = "balanced",
        password: str = "",
    ) -> dict[str, Any]:
        """压缩 PDF 体积（支持 `"lossless"` / `"balanced"` / `"compact"` 三档）。"""
        from PIL import Image
        from pypdf import PdfWriter

        lvl = str(level or "balanced").strip().lower()
        if lvl not in ("lossless", "balanced", "compact"):
            raise ValueError(f"不支持的压缩级别: {level}（仅支持 lossless / balanced / compact）")

        src = Path(input_path)
        orig_bytes = src.stat().st_size
        reader = self._open_reader(src, password=password)
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)

        max_side = 1600 if lvl == "balanced" else (1100 if lvl == "compact" else 0)
        jpeg_q = 78 if lvl == "balanced" else (58 if lvl == "compact" else 0)

        for page in writer.pages:
            if lvl in ("balanced", "compact"):
                for img_obj in list(getattr(page, "images", []) or []):
                    try:
                        with Image.open(io.BytesIO(img_obj.data)) as im:
                            if im.width < 64 and im.height < 64:
                                continue
                            # 保留带透明通道的小图标或蒙版避免黑底
                            if im.mode in ("RGBA", "LA") or ("transparency" in im.info):
                                continue
                            rgb = im.convert("RGB")
                            resized = False
                            if max_side > 0 and max(rgb.width, rgb.height) > max_side:
                                sc = max_side / float(max(rgb.width, rgb.height))
                                nw = max(1, int(round(rgb.width * sc)))
                                nh = max(1, int(round(rgb.height * sc)))
                                rgb = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
                                resized = True
                            # 仅当重编码确实能减小体积（或已缩放）时才替换，避免反向膨胀
                            test_buf = io.BytesIO()
                            rgb.save(test_buf, format="JPEG", quality=jpeg_q, optimize=True)
                            if resized or test_buf.tell() < len(img_obj.data):
                                img_obj.replace(rgb, quality=jpeg_q)
                    except Exception:
                        continue
            try:
                page.compress_content_streams()
            except Exception:
                pass

        try:
            writer.compress_identical_objects(remove_duplicates=True, remove_unreferenced=True)
        except Exception:
            pass

        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with open(out_p, "wb") as f:
            writer.write(f)

        comp_bytes = out_p.stat().st_size
        saved_ratio = (orig_bytes - comp_bytes) / float(orig_bytes) if orig_bytes > 0 else 0.0
        return {
            "output_path": str(out_p),
            "original_bytes": int(orig_bytes),
            "compressed_bytes": int(comp_bytes),
            "saved_ratio": round(saved_ratio, 4),
            "pages": len(writer.pages),
            "level": lvl,
        }

    @staticmethod
    def generate_signature_image(
        text: str,
        output_path: Path | str,
        *,
        style: str = "seal",
        color: str = "#D92D20",
        size: int = 320,
    ) -> Path:
        """生成透明背景 PNG 电子印章（`seal` 圆章 / `chop` 方章）或手写体签名（`signature`）。"""
        import math
        from PIL import Image, ImageDraw

        content = (text or "").strip()
        if not content:
            raise ValueError("印章或签名文本不能为空")

        st = str(style or "seal").strip().lower()
        sz = max(128, min(1024, int(size)))
        rgb = PdfService._parse_hex_rgb(color)
        rgba = (*rgb, 240)

        if st == "seal":
            img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            cx, cy = sz / 2.0, sz / 2.0
            outer_r = sz * 0.46
            border_w = max(4, int(round(sz * 0.032)))
            draw.ellipse(
                [cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r],
                outline=rgba,
                width=border_w,
            )
            inner_r = sz * 0.415
            draw.ellipse(
                [cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r],
                outline=(*rgb, 180),
                width=max(1, border_w // 4),
            )

            # 中心五角星
            star_r = sz * 0.145
            star_ir = star_r * 0.382
            pts = []
            for k in range(10):
                ang = -math.pi / 2.0 + k * math.pi / 5.0
                rad = star_r if k % 2 == 0 else star_ir
                pts.append((cx + math.cos(ang) * rad, cy + math.sin(ang) * rad))
            draw.polygon(pts, fill=rgba)

            # 环排顶部文字
            chars = list(content)
            text_r = sz * 0.315
            font_px = max(14, int(round(sz * (0.115 if len(chars) <= 8 else 0.09))))
            font = PdfService._load_watermark_font(font_px)
            n = len(chars)
            span_deg = min(220.0, max(90.0, (n - 1) * 26.0))
            start_deg = 90.0 + span_deg / 2.0
            step_deg = span_deg / max(1, n - 1) if n > 1 else 0.0
            for i, ch in enumerate(chars):
                deg = 90.0 if n == 1 else (start_deg - i * step_deg)
                rad = math.radians(deg)
                tx = cx + math.cos(rad) * text_r
                ty = cy - math.sin(rad) * text_r
                glyph_sz = int(font_px * 2.2)
                g_img = Image.new("RGBA", (glyph_sz, glyph_sz), (0, 0, 0, 0))
                gd = ImageDraw.Draw(g_img)
                bb = gd.textbbox((0, 0), ch, font=font)
                gw, gh = bb[2] - bb[0], bb[3] - bb[1]
                gd.text(
                    ((glyph_sz - gw) / 2.0 - bb[0], (glyph_sz - gh) / 2.0 - bb[1]),
                    ch,
                    font=font,
                    fill=rgba,
                )
                rot_g = g_img.rotate(deg - 90.0, resample=Image.Resampling.BICUBIC, expand=True)
                img.alpha_composite(
                    rot_g,
                    dest=(int(round(tx - rot_g.width / 2.0)), int(round(ty - rot_g.height / 2.0))),
                )

        elif st == "chop":
            img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            pad = int(round(sz * 0.06))
            bw = max(5, int(round(sz * 0.045)))
            draw.rectangle([pad, pad, sz - pad, sz - pad], outline=rgba, width=bw)
            in_pad = pad + bw + max(4, int(sz * 0.02))
            draw.rectangle([in_pad, in_pad, sz - in_pad, sz - in_pad], outline=(*rgb, 180), width=max(1, bw // 3))

            chars = content[:4]
            inner_sz = sz - 2 * (in_pad + int(sz * 0.03))
            if len(chars) <= 1:
                font = PdfService._load_watermark_font(int(inner_sz * 0.72))
                bb = draw.textbbox((0, 0), chars, font=font)
                draw.text(((sz - (bb[2] - bb[0])) / 2.0 - bb[0], (sz - (bb[3] - bb[1])) / 2.0 - bb[1]), chars, font=font, fill=rgba)
            elif len(chars) == 2:
                font = PdfService._load_watermark_font(int(inner_sz * 0.44))
                for i, ch in enumerate(chars):
                    bb = draw.textbbox((0, 0), ch, font=font)
                    cx = sz * (0.68 if i == 0 else 0.32)
                    draw.text((cx - (bb[2] - bb[0]) / 2.0 - bb[0], (sz - (bb[3] - bb[1])) / 2.0 - bb[1]), ch, font=font, fill=rgba)
            else:
                # 传统印章 2x2 从右到左竖排
                display_chars = chars if len(chars) == 4 else (chars + "印")
                positions = [(0.66, 0.32), (0.66, 0.68), (0.34, 0.32), (0.34, 0.68)]
                font = PdfService._load_watermark_font(int(inner_sz * 0.42))
                for ch, (rx, ry) in zip(display_chars, positions):
                    bb = draw.textbbox((0, 0), ch, font=font)
                    draw.text(
                        (sz * rx - (bb[2] - bb[0]) / 2.0 - bb[0], sz * ry - (bb[3] - bb[1]) / 2.0 - bb[1]),
                        ch,
                        font=font,
                        fill=rgba,
                    )

        else:
            # 手写体签名 PNG（透明背景）
            sig_w = max(sz * 2, int(sz * max(1.4, len(content) * 0.45)))
            sig_h = int(sz * 0.72)
            img = Image.new("RGBA", (sig_w, sig_h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            sig_rgb = rgb if color.lower() != "#d92d20" else (18, 24, 38)
            sig_rgba = (*sig_rgb, 248)
            font_px = max(28, int(sig_h * 0.56))
            font = PdfService._load_watermark_font(font_px)
            bb = draw.textbbox((0, 0), content, font=font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            # 若超宽按比例缩小字号
            if tw > sig_w * 0.86:
                font_px = max(20, int(font_px * (sig_w * 0.86) / max(1, tw)))
                font = PdfService._load_watermark_font(font_px)
                bb = draw.textbbox((0, 0), content, font=font)
                tw, th = bb[2] - bb[0], bb[3] - bb[1]
            tx = (sig_w - tw) / 2.0 - bb[0]
            ty = (sig_h - th) * 0.40 - bb[1]
            draw.text((tx, ty), content, font=font, fill=sig_rgba)
            # 轻巧斜切仿手写连笔效果 + 底部笔锋弧线
            shear = -0.14
            img = img.transform(
                img.size,
                Image.Transform.AFFINE,
                (1, shear, -shear * sig_h * 0.5, 0, 1, 0),
                resample=Image.Resampling.BICUBIC,
            )
            draw = ImageDraw.Draw(img)
            line_y = int(sig_h * 0.78)
            lx1 = max(16, int((sig_w - tw) * 0.48))
            lx2 = min(sig_w - 16, int((sig_w + tw) * 0.52 + 12))
            draw.line([(lx1, line_y), (lx2, line_y - 6)], fill=(*sig_rgb, 210), width=max(2, sig_h // 55))

        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_p, format="PNG")
        return out_p

    def stamp_signature_or_seal(
        self,
        input_path: Path | str,
        signature_image_path: Path | str,
        output_path: Path | str,
        *,
        page_indices: Optional[list[int]] = None,
        x_ratio: float = 0.72,
        y_ratio: float = 0.12,
        width_ratio: float = 0.22,
        opacity: float = 1.0,
        password: str = "",
    ) -> Path:
        """使用纯 PDF XObject 图像 + `/SMask` 透明蒙版将签名/印章无损叠加到指定页面（无 reportlab 依赖）。"""
        import zlib
        from PIL import Image
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import (
            DecodedStreamObject,
            DictionaryObject,
            EncodedStreamObject,
            NameObject,
            NumberObject,
        )

        sig_p = Path(signature_image_path)
        if not sig_p.is_file():
            raise FileNotFoundError(f"签名/印章图片不存在: {sig_p}")

        with Image.open(sig_p) as im:
            rgba = im.convert("RGBA")
            img_w, img_h = rgba.size
            rgb_bytes = rgba.convert("RGB").tobytes()
            alpha_arr = rgba.split()[3]
            op = max(0.05, min(1.0, float(opacity)))
            if op < 0.999:
                alpha_arr = alpha_arr.point(lambda px: int(round(px * op)))
            alpha_bytes = alpha_arr.tobytes()

        reader = self._open_reader(Path(input_path), password=password)
        total = len(reader.pages)
        if page_indices is None:
            targets = set(range(total))
        else:
            targets = {int(i) for i in page_indices if 0 <= int(i) < total}

        writer = PdfWriter()
        overlay_cache: dict[tuple[int, int, float, float], Any] = {}

        for idx, page in enumerate(reader.pages):
            added = writer.add_page(page)
            if idx not in targets:
                continue
            box = added.mediabox
            llx = float(box.left)
            lly = float(box.bottom)
            w_pt = max(16.0, float(box.width))
            h_pt = max(16.0, float(box.height))
            key = (int(round(w_pt)), int(round(h_pt)), round(llx, 1), round(lly, 1))
            if key not in overlay_cache:
                ov_writer = PdfWriter()
                ov_page = ov_writer.add_blank_page(width=w_pt, height=h_pt)

                mask_stream = EncodedStreamObject()
                mask_stream._data = zlib.compress(alpha_bytes, level=6)
                mask_stream[NameObject("/Type")] = NameObject("/XObject")
                mask_stream[NameObject("/Subtype")] = NameObject("/Image")
                mask_stream[NameObject("/Width")] = NumberObject(img_w)
                mask_stream[NameObject("/Height")] = NumberObject(img_h)
                mask_stream[NameObject("/ColorSpace")] = NameObject("/DeviceGray")
                mask_stream[NameObject("/BitsPerComponent")] = NumberObject(8)
                mask_stream[NameObject("/Filter")] = NameObject("/FlateDecode")
                mask_ref = ov_writer._add_object(mask_stream)

                img_stream = EncodedStreamObject()
                img_stream._data = zlib.compress(rgb_bytes, level=6)
                img_stream[NameObject("/Type")] = NameObject("/XObject")
                img_stream[NameObject("/Subtype")] = NameObject("/Image")
                img_stream[NameObject("/Width")] = NumberObject(img_w)
                img_stream[NameObject("/Height")] = NumberObject(img_h)
                img_stream[NameObject("/ColorSpace")] = NameObject("/DeviceRGB")
                img_stream[NameObject("/BitsPerComponent")] = NumberObject(8)
                img_stream[NameObject("/Filter")] = NameObject("/FlateDecode")
                img_stream[NameObject("/SMask")] = mask_ref
                img_ref = ov_writer._add_object(img_stream)

                draw_w = max(12.0, w_pt * max(0.02, min(0.95, float(width_ratio))))
                draw_h = draw_w * (img_h / float(max(1, img_w)))
                pos_x = llx + w_pt * float(x_ratio)
                pos_y = lly + h_pt * float(y_ratio)

                content = DecodedStreamObject()
                content.set_data(
                    f"q {draw_w:.2f} 0 0 {draw_h:.2f} {pos_x:.2f} {pos_y:.2f} cm /ImSig Do Q".encode("ascii")
                )
                ov_page[NameObject("/Resources")] = DictionaryObject({
                    NameObject("/XObject"): DictionaryObject({NameObject("/ImSig"): img_ref})
                })
                ov_page[NameObject("/Contents")] = ov_writer._add_object(content)

                buf = io.BytesIO()
                ov_writer.write(buf)
                buf.seek(0)
                overlay_cache[key] = PdfReader(buf).pages[0]

            added.merge_page(overlay_cache[key], over=True)

        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with open(out_p, "wb") as f:
            writer.write(f)
        return out_p

    def compare_pdfs(
        self,
        pdf_a: Path | str,
        pdf_b: Path | str,
        *,
        max_pages: int = 30,
        dpi: int = 110,
        password_a: str = "",
        password_b: str = "",
        diff_output_dir: Optional[Path | str] = None,
    ) -> dict[str, Any]:
        """逐页对比两份 PDF 的文本差异（unified diff）与视觉像素差异（可选输出差异热力图）。"""
        import difflib
        import cv2
        import numpy as np
        from PIL import Image

        path_a = Path(pdf_a)
        path_b = Path(pdf_b)
        reader_a = self._open_reader(path_a, password=password_a)
        reader_b = self._open_reader(path_b, password=password_b)
        pages_a = len(reader_a.pages)
        pages_b = len(reader_b.pages)
        compared = min(max(pages_a, pages_b), max(1, int(max_pages)))

        imgs_a = self.render_pages_to_images(path_a, dpi=dpi, max_pages=compared, password=password_a)
        imgs_b = self.render_pages_to_images(path_b, dpi=dpi, max_pages=compared, password=password_b)

        out_dir: Optional[Path] = None
        if diff_output_dir is not None:
            out_dir = Path(diff_output_dir)
            out_dir.mkdir(parents=True, exist_ok=True)

        page_reports: list[dict[str, Any]] = []
        changed_pages = 0
        visual_ratios: list[float] = []

        for idx in range(compared):
            txt_a = (reader_a.pages[idx].extract_text() or "") if idx < pages_a else ""
            txt_b = (reader_b.pages[idx].extract_text() or "") if idx < pages_b else ""
            diff_lines = list(
                difflib.unified_diff(
                    txt_a.splitlines(),
                    txt_b.splitlines(),
                    fromfile=f"{path_a.name}:p{idx + 1}",
                    tofile=f"{path_b.name}:p{idx + 1}",
                    lineterm="",
                )
            )
            text_changed = bool(diff_lines)

            im_a = imgs_a[idx] if idx < len(imgs_a) else None
            im_b = imgs_b[idx] if idx < len(imgs_b) else None
            diff_img_path = ""
            visual_ratio = 0.0

            if im_a is None and im_b is None:
                visual_ratio = 0.0
            elif im_a is None or im_b is None:
                visual_ratio = 1.0
                if out_dir is not None:
                    single = (im_a or im_b).convert("RGB")
                    dp = out_dir / f"diff_page_{idx + 1:03d}.png"
                    single.save(dp, format="PNG")
                    diff_img_path = str(dp)
            else:
                arr_a = np.array(im_a.convert("RGB"))
                arr_b = np.array(im_b.convert("RGB"))
                if arr_a.shape[:2] != arr_b.shape[:2]:
                    arr_b = cv2.resize(arr_b, (arr_a.shape[1], arr_a.shape[0]), interpolation=cv2.INTER_AREA)
                diff = cv2.absdiff(arr_a, arr_b)
                gray_diff = cv2.cvtColor(diff, cv2.COLOR_RGB2GRAY)
                _, mask = cv2.threshold(gray_diff, 18, 255, cv2.THRESH_BINARY)
                visual_ratio = float(np.count_nonzero(mask)) / float(max(1, mask.size))

                if out_dir is not None:
                    # 叠加红色高亮与轻微热力图效果
                    dimmed = (arr_a.astype(np.float32) * 0.45 + 140.0).clip(0, 255).astype(np.uint8)
                    heat = cv2.applyColorMap(cv2.normalize(gray_diff, None, 0, 255, cv2.NORM_MINMAX), cv2.COLORMAP_JET)
                    heat_rgb = cv2.cvtColor(heat, cv2.COLOR_BGR2RGB)
                    vis = dimmed.copy()
                    changed = mask > 0
                    vis[changed] = np.clip(
                        dimmed[changed].astype(np.float32) * 0.25 + heat_rgb[changed].astype(np.float32) * 0.75,
                        0, 255
                    ).astype(np.uint8)
                    dp = out_dir / f"diff_page_{idx + 1:03d}.png"
                    Image.fromarray(vis, mode="RGB").save(dp, format="PNG")
                    diff_img_path = str(dp)

            visual_ratios.append(visual_ratio)
            if text_changed or visual_ratio > 0.001:
                changed_pages += 1

            page_reports.append({
                "page": idx + 1,
                "text_changed": text_changed,
                "text_diff": "\n".join(diff_lines),
                "visual_diff_ratio": round(visual_ratio, 5),
                "diff_image_path": diff_img_path,
            })

        avg_vis = sum(visual_ratios) / max(1, len(visual_ratios))
        max_vis = max(visual_ratios) if visual_ratios else 0.0
        return {
            "pages_a": pages_a,
            "pages_b": pages_b,
            "compared_pages": compared,
            "pages": page_reports,
            "summary": {
                "changed_pages": changed_pages,
                "avg_visual_diff_ratio": round(avg_vis, 5),
                "max_visual_diff_ratio": round(max_vis, 5),
                "identical": (pages_a == pages_b and changed_pages == 0),
            },
        }
