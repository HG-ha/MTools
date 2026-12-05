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
