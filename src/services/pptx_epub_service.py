# -*- coding: utf-8 -*-
"""零新增依赖 PPTX 演示文稿与 EPUB 电子书透视、文本/演讲者备注提取、原图导出及 Markdown 生成 PPTX 服务。"""

from __future__ import annotations

import html
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


_MEDIA_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".tif", ".tiff",
    ".mp3", ".wav", ".m4a", ".ogg", ".mp4", ".webm", ".mov",
}


def _fmt_bytes(num: int) -> str:
    val = float(max(0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} GB"


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


class _XhtmlToMarkdownParser(HTMLParser):
    """将 EPUB 内的 XHTML 章节清洗转换为结构化 Markdown。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: list[str] = []
        self._in_pre = False
        self.first_heading: str = ""
        self._capture_heading = False
        self._heading_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "head", "svg"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            lvl = int(t[1])
            self._chunks.append(f"\n\n{'#' * lvl} ")
            if not self.first_heading:
                self._capture_heading = True
                self._heading_buf.clear()
        elif t in ("p", "div", "section", "article"):
            self._chunks.append("\n\n")
        elif t == "br":
            self._chunks.append("\n")
        elif t == "li":
            self._chunks.append("\n- ")
        elif t == "blockquote":
            self._chunks.append("\n\n> ")
        elif t == "pre":
            self._in_pre = True
            self._chunks.append("\n\n```\n")
        elif t == "code" and not self._in_pre:
            self._chunks.append("`")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "head", "svg"):
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            if self._capture_heading:
                self.first_heading = "".join(self._heading_buf).strip()
                self._capture_heading = False
            self._chunks.append("\n")
        elif t == "pre":
            self._in_pre = False
            self._chunks.append("\n```\n")
        elif t == "code" and not self._in_pre:
            self._chunks.append("`")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        txt = data if self._in_pre else re.sub(r"[ \t\r\n]+", " ", data)
        self._chunks.append(txt)
        if self._capture_heading:
            self._heading_buf.append(txt)

    def get_markdown(self) -> str:
        raw = "".join(self._chunks)
        cleaned = re.sub(r"\n{3,}", "\n\n", raw)
        lines = [ln.rstrip() for ln in cleaned.splitlines()]
        return "\n".join(lines).strip()


class PptxEpubService:
    """纯标准库实现 .pptx 与 .epub 解析、Markdown 转换、内嵌素材提取及 Markdown 生成 .pptx。"""

    @classmethod
    def inspect_document(cls, file_path: str | Path) -> dict[str, Any]:
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"文件不存在: {p}")
        ext = p.suffix.lower()
        if ext == ".pptx":
            return cls.parse_pptx(p)
        if ext == ".epub":
            return cls.parse_epub(p)
        raise ValueError(f"暂不支持的文件格式 '{ext}'（目前支持 .pptx 与 .epub）")

    # ── 1. PPTX 解析（按真实放映顺序提取标题、正文、表格、演讲者备注与媒体）──

    @classmethod
    def parse_pptx(cls, pptx_path: str | Path) -> dict[str, Any]:
        path = Path(pptx_path)
        ns = {
            "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        }
        with zipfile.ZipFile(path, "r") as zf:
            names_set = set(zf.namelist())
            slide_paths = cls._resolve_pptx_slide_order(zf, names_set, ns)

            slides: list[dict[str, Any]] = []
            md_blocks: list[str] = [f"# {path.stem}"]
            total_chars = 0

            for idx, spath in enumerate(slide_paths, 1):
                if spath not in names_set:
                    continue
                root = ET.fromstring(zf.read(spath))
                title, paragraphs, tables = cls._extract_slide_shapes(root, ns)
                notes = cls._extract_slide_notes(zf, spath, names_set)

                slide_title = title or f"第 {idx} 页"
                sec_lines = [f"## 第 {idx} 页：{slide_title}"]
                for para in paragraphs:
                    if para != title:
                        sec_lines.append(f"- {para}")
                for tbl in tables:
                    sec_lines.append("")
                    sec_lines.extend(cls._rows_to_markdown_table(tbl))
                if notes:
                    sec_lines.append("")
                    for nline in notes.splitlines():
                        if nline.strip():
                            sec_lines.append(f"> 备注：{nline.strip()}")

                sec_md = "\n".join(sec_lines)
                total_chars += sum(len(x) for x in paragraphs) + len(notes) + len(title)
                slides.append(
                    {
                        "index": idx,
                        "title": slide_title,
                        "paragraphs": paragraphs,
                        "tables_count": len(tables),
                        "notes": notes,
                        "markdown": sec_md,
                    }
                )
                md_blocks.append(sec_md)

            media_items = cls._collect_zip_media(zf)

        return {
            "format": "pptx",
            "file_name": path.name,
            "file_path": str(path),
            "title": path.stem,
            "author": "",
            "unit_label": "幻灯片",
            "sections_count": len(slides),
            "total_chars": total_chars,
            "media_count": len(media_items),
            "sections": slides,
            "media": media_items,
            "markdown": "\n\n---\n\n".join(md_blocks),
        }

    @staticmethod
    def _resolve_pptx_slide_order(zf: zipfile.ZipFile, names_set: set[str], ns: dict[str, str]) -> list[str]:
        rels_path = "ppt/_rels/presentation.xml.rels"
        pres_path = "ppt/presentation.xml"
        rid_to_target: dict[str, str] = {}
        if rels_path in names_set:
            rels_root = ET.fromstring(zf.read(rels_path))
            for rel in rels_root:
                if _local_name(rel.tag) == "Relationship":
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "").lstrip("/")
                    if rid and target:
                        full = target if target.startswith("ppt/") else posixpath.normpath(posixpath.join("ppt", target))
                        rid_to_target[rid] = full

        ordered: list[str] = []
        if pres_path in names_set and rid_to_target:
            pres_root = ET.fromstring(zf.read(pres_path))
            for sld_id in pres_root.findall(".//p:sldIdLst/p:sldId", ns):
                rid = sld_id.attrib.get(f"{{{ns['r']}}}id", "")
                if rid in rid_to_target:
                    ordered.append(rid_to_target[rid])
        if ordered:
            return ordered

        fallback = [n for n in names_set if re.match(r"^ppt/slides/slide\d+\.xml$", n)]
        fallback.sort(key=lambda s: int(re.search(r"(\d+)", s).group(1)))  # type: ignore[union-attr]
        return fallback

    @staticmethod
    def _extract_slide_shapes(root: ET.Element, ns: dict[str, str]) -> tuple[str, list[str], list[list[list[str]]]]:
        title = ""
        paragraphs: list[str] = []
        tables: list[list[list[str]]] = []

        for sp in root.findall(".//p:sp", ns):
            is_title_ph = False
            ph = sp.find(".//p:nvSpPr/p:nvPr/p:ph", ns)
            if ph is not None and ph.attrib.get("type", "") in ("title", "ctrTitle"):
                is_title_ph = True

            sp_lines: list[str] = []
            for p_elem in sp.findall(".//a:p", ns):
                runs = [t.text for t in p_elem.findall(".//a:t", ns) if t.text]
                line = "".join(runs).strip()
                if line:
                    sp_lines.append(line)
            if is_title_ph and sp_lines and not title:
                title = " ".join(sp_lines)
            paragraphs.extend(sp_lines)

        for tbl in root.findall(".//a:tbl", ns):
            rows: list[list[str]] = []
            for tr in tbl.findall("./a:tr", ns):
                cells: list[str] = []
                for tc in tr.findall("./a:tc", ns):
                    txts = [t.text.strip() for t in tc.findall(".//a:t", ns) if t.text and t.text.strip()]
                    cells.append(" ".join(txts))
                if any(cells):
                    rows.append(cells)
            if rows:
                tables.append(rows)

        if not title and paragraphs:
            title = paragraphs[0][:60]
        return title, paragraphs, tables

    @staticmethod
    def _extract_slide_notes(zf: zipfile.ZipFile, slide_path: str, names_set: set[str]) -> str:
        sdir, sname = posixpath.split(slide_path)
        rels_path = posixpath.join(sdir, "_rels", f"{sname}.rels")
        if rels_path not in names_set:
            return ""
        rels_root = ET.fromstring(zf.read(rels_path))
        for rel in rels_root:
            if _local_name(rel.tag) == "Relationship" and "notesSlide" in rel.attrib.get("Type", ""):
                target = rel.attrib.get("Target", "")
                note_path = posixpath.normpath(posixpath.join(sdir, target))
                if note_path in names_set:
                    nroot = ET.fromstring(zf.read(note_path))
                    lines: list[str] = []
                    for elem in nroot.iter():
                        if _local_name(elem.tag) == "p":
                            runs = [ch.text for ch in elem.iter() if _local_name(ch.tag) == "t" and ch.text]
                            ln = "".join(runs).strip()
                            # 过滤页码占位数字
                            if ln and not ln.isdigit():
                                lines.append(ln)
                    return "\n".join(lines)
        return ""

    @staticmethod
    def _rows_to_markdown_table(rows: list[list[str]]) -> list[str]:
        if not rows:
            return []
        col_cnt = max(len(r) for r in rows)
        norm = [r + [""] * (col_cnt - len(r)) for r in rows]
        esc = lambda s: s.replace("|", "\\|").replace("\n", " ")
        out = [
            "| " + " | ".join(esc(c) for c in norm[0]) + " |",
            "| " + " | ".join(["---"] * col_cnt) + " |",
        ]
        for r in norm[1:]:
            out.append("| " + " | ".join(esc(c) for c in r) + " |")
        return out

    # ── 2. EPUB 解析（容器定位 -> OPF 元数据与 Spine 阅读顺序 -> XHTML 转 Markdown）──

    @classmethod
    def parse_epub(cls, epub_path: str | Path) -> dict[str, Any]:
        path = Path(epub_path)
        with zipfile.ZipFile(path, "r") as zf:
            names_set = set(zf.namelist())
            opf_path = ""
            if "META-INF/container.xml" in names_set:
                croot = ET.fromstring(zf.read("META-INF/container.xml"))
                for elem in croot.iter():
                    if _local_name(elem.tag) == "rootfile" and elem.attrib.get("full-path"):
                        opf_path = elem.attrib["full-path"]
                        break
            if not opf_path:
                candidates = [n for n in names_set if n.lower().endswith(".opf")]
                if not candidates:
                    raise ValueError("EPUB 内未找到 OPF 元数据清单文件")
                opf_path = candidates[0]

            opf_dir = posixpath.dirname(opf_path)
            opf_root = ET.fromstring(zf.read(opf_path))

            book_title = path.stem
            author = ""
            manifest: dict[str, tuple[str, str]] = {}
            spine_ids: list[str] = []

            for elem in opf_root.iter():
                lname = _local_name(elem.tag)
                if lname == "title" and elem.text and elem.text.strip():
                    book_title = elem.text.strip()
                elif lname == "creator" and elem.text and elem.text.strip() and not author:
                    author = elem.text.strip()
                elif lname == "item":
                    iid = elem.attrib.get("id", "")
                    href = elem.attrib.get("href", "")
                    mtype = elem.attrib.get("media-type", "")
                    if iid and href:
                        from urllib.parse import unquote as _unquote
                        clean_href = _unquote(href.split("#", 1)[0])
                        full_href = posixpath.normpath(posixpath.join(opf_dir, clean_href)) if opf_dir else posixpath.normpath(clean_href)
                        manifest[iid] = (full_href, mtype)
                elif lname == "itemref":
                    idref = elem.attrib.get("idref", "")
                    if idref:
                        spine_ids.append(idref)

            chapter_paths = [manifest[i][0] for i in spine_ids if i in manifest]
            if not chapter_paths:
                chapter_paths = [
                    href for href, mtype in manifest.values() if "html" in mtype.lower() or href.endswith((".xhtml", ".html", ".htm"))
                ]

            chapters: list[dict[str, Any]] = []
            md_blocks: list[str] = [f"# {book_title}" + (f"\n\n*作者：{author}*" if author else "")]
            total_chars = 0

            for idx, cpath in enumerate(chapter_paths, 1):
                norm_cpath = cpath.replace("\\", "/").lstrip("/")
                if cpath not in names_set and norm_cpath in names_set:
                    cpath = norm_cpath
                if cpath not in names_set:
                    continue
                raw_html = zf.read(cpath).decode("utf-8", errors="replace")
                parser = _XhtmlToMarkdownParser()
                parser.feed(raw_html)
                chap_md = parser.get_markdown()
                if not chap_md.strip():
                    continue
                chap_title = parser.first_heading or f"第 {len(chapters) + 1} 章 ({posixpath.basename(cpath)})"
                if not chap_md.lstrip().startswith("#"):
                    chap_md = f"## {chap_title}\n\n{chap_md}"
                total_chars += len(chap_md)
                chapters.append(
                    {
                        "index": len(chapters) + 1,
                        "title": chap_title,
                        "notes": "",
                        "markdown": chap_md,
                    }
                )
                md_blocks.append(chap_md)

            media_items = cls._collect_zip_media(zf)

        return {
            "format": "epub",
            "file_name": path.name,
            "file_path": str(path),
            "title": book_title,
            "author": author,
            "unit_label": "章节",
            "sections_count": len(chapters),
            "total_chars": total_chars,
            "media_count": len(media_items),
            "sections": chapters,
            "media": media_items,
            "markdown": "\n\n---\n\n".join(md_blocks),
        }

    # ── 3. 内嵌图片与音视频素材枚举和批量无损导出 ──

    @staticmethod
    def _collect_zip_media(zf: zipfile.ZipFile) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            ext = posixpath.splitext(info.filename)[1].lower()
            if ext in _MEDIA_EXTENSIONS or info.filename.startswith("ppt/media/"):
                out.append(
                    {
                        "zip_path": info.filename,
                        "name": posixpath.basename(info.filename),
                        "ext": ext.lstrip(".") or "bin",
                        "size_bytes": info.file_size,
                        "size_human": _fmt_bytes(info.file_size),
                    }
                )
        return out

    @staticmethod
    def extract_media_files(
        archive_path: str | Path,
        output_dir: str | Path,
        *,
        only_zip_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        src = Path(archive_path)
        dst_dir = Path(output_dir)
        dst_dir.mkdir(parents=True, exist_ok=True)
        allow = set(only_zip_paths) if only_zip_paths is not None else None
        saved: list[str] = []

        with zipfile.ZipFile(src, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                ext = posixpath.splitext(info.filename)[1].lower()
                if allow is not None:
                    if info.filename not in allow:
                        continue
                elif not (ext in _MEDIA_EXTENSIONS or info.filename.startswith("ppt/media/")):
                    continue

                norm_name = info.filename.replace("\\", "/")
                base_name = posixpath.basename(norm_name) or "media.bin"
                if base_name in (".", "..") or "\x00" in base_name:
                    continue
                dst_root = dst_dir.resolve()
                target = (dst_root / base_name).resolve()
                if target.parent != dst_root:
                    raise ValueError(f"检测到非法素材文件名穿越: {info.filename}")
                seq = 1
                while target.exists():
                    target = (dst_root / f"{Path(base_name).stem}_{seq}{Path(base_name).suffix}").resolve()
                    if target.parent != dst_root:
                        raise ValueError(f"检测到非法素材文件名穿越: {info.filename}")
                    seq += 1
                target.write_bytes(zf.read(info.filename))
                saved.append(str(target))

        return {"ok": True, "extracted_count": len(saved), "output_dir": str(dst_dir), "files": saved}

    # ── 4. Markdown 大纲解析并生成标准 16:9 OOXML .pptx 演示文稿 ──

    @staticmethod
    def parse_markdown_outline(markdown_text: str) -> list[dict[str, Any]]:
        """解析 `# 封面标题` / `## 分页标题` / `- 要点`（或 `---` 分页）为幻灯片结构列表。"""
        raw = (markdown_text or "").strip()
        if not raw:
            return []

        slides: list[dict[str, Any]] = []
        cur: dict[str, Any] | None = None

        for raw_line in raw.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line in ("---", "***"):
                if cur and (cur["title"] or cur["bullets"]):
                    slides.append(cur)
                cur = None
                continue
            if line.startswith("# ") and not line.startswith("## "):
                if cur and (cur["title"] or cur["bullets"]):
                    slides.append(cur)
                cur = {"kind": "cover", "title": line[2:].strip(), "bullets": []}
            elif line.startswith("## ") or line.startswith("### "):
                if cur and (cur["title"] or cur["bullets"]):
                    slides.append(cur)
                heading = re.sub(r"^#{2,3}\s+", "", line).strip()
                cur = {"kind": "content", "title": heading, "bullets": []}
            else:
                bullet = re.sub(r"^[-*+]\s+|^\d+\.\s+", "", line).strip()
                if cur is None:
                    cur = {"kind": "content", "title": bullet[:48], "bullets": []}
                else:
                    cur["bullets"].append(bullet)

        if cur and (cur["title"] or cur["bullets"]):
            slides.append(cur)
        return slides

    @classmethod
    def generate_pptx_from_markdown(cls, markdown_text: str, output_path: str | Path) -> dict[str, Any]:
        """纯标准库生成兼容 PowerPoint / Keynote / WPS 的 16:9 宽屏 .pptx 文件。"""
        slides = cls.parse_markdown_outline(markdown_text)
        if not slides:
            raise ValueError("请输入至少包含一页标题或要点的 Markdown 大纲")

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # 1. [Content_Types].xml
            slide_overrides = "\n".join(
                f'  <Override PartName="/ppt/slides/slide{i}.xml" '
                f'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
                for i in range(1, len(slides) + 1)
            )
            zf.writestr(
                "[Content_Types].xml",
                f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
  <Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>
  <Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>
  <Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>
{slide_overrides}
</Types>""",
            )

            # 2. _rels/.rels
            zf.writestr(
                "_rels/.rels",
                """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>
</Relationships>""",
            )

            # 3. ppt/_rels/presentation.xml.rels & ppt/presentation.xml
            pres_rels = [
                '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>',
                '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>',
            ]
            sld_id_entries: list[str] = []
            for i in range(1, len(slides) + 1):
                rid = f"rId{i + 2}"
                pres_rels.append(
                    f'  <Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{i}.xml"/>'
                )
                sld_id_entries.append(f'    <p:sldId id="{255 + i}" r:id="{rid}"/>')

            zf.writestr(
                "ppt/_rels/presentation.xml.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
                + "\n".join(pres_rels)
                + "\n</Relationships>",
            )

            zf.writestr(
                "ppt/presentation.xml",
                f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
                xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:sldMasterIdLst>
    <p:sldMasterId id="2147483648" r:id="rId1"/>
  </p:sldMasterIdLst>
  <p:sldIdLst>
{chr(10).join(sld_id_entries)}
  </p:sldIdLst>
  <p:sldSz cx="12192000" cy="6858000"/>
  <p:notesSz cx="6858000" cy="9144000"/>
</p:presentation>""",
            )

            # 4. Slide Master, Layout & Theme
            zf.writestr(
                "ppt/slideMasters/_rels/slideMaster1.xml.rels",
                """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>
</Relationships>""",
            )
            zf.writestr(
                "ppt/slideMasters/slideMaster1.xml",
                """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
             xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
             xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld><p:spTree>
    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
    <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
  </p:spTree></p:cSld>
  <p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>
  <p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>
</p:sldMaster>""",
            )
            zf.writestr(
                "ppt/slideLayouts/_rels/slideLayout1.xml.rels",
                """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>
</Relationships>""",
            )
            zf.writestr(
                "ppt/slideLayouts/slideLayout1.xml",
                """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
             xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
             xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="blank">
  <p:cSld name="Blank"><p:spTree>
    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
    <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
  </p:spTree></p:cSld>
  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>
</p:sldLayout>""",
            )
            zf.writestr("ppt/theme/theme1.xml", cls._minimal_theme_xml())

            # 5. 各页幻灯片 XML
            slide_rel_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>
</Relationships>"""

            for idx, sld in enumerate(slides, 1):
                zf.writestr(f"ppt/slides/_rels/slide{idx}.xml.rels", slide_rel_xml)
                zf.writestr(f"ppt/slides/slide{idx}.xml", cls._build_slide_xml(sld))

        return {"ok": True, "output_path": str(out), "slides_count": len(slides)}

    @staticmethod
    def _build_slide_xml(sld: dict[str, Any]) -> str:
        is_cover = sld.get("kind") == "cover"
        _xml_bad = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
        title_esc = html.escape(_xml_bad.sub("", str(sld.get("title") or "")))
        bullets = [html.escape(_xml_bad.sub("", str(b))) for b in (sld.get("bullets") or []) if str(b).strip()]

        if is_cover:
            title_y = "2150000"
            title_sz = "4400"
            ph_type = 'ctrTitle'
            align = 'ctr'
            sub_paras = "\n".join(
                f'<a:p><a:pPr algn="ctr"/><a:r><a:rPr lang="zh-CN" sz="2200"><a:solidFill><a:srgbClr val="556070"/></a:solidFill></a:rPr><a:t>{b}</a:t></a:r></a:p>'
                for b in bullets
            ) or '<a:p><a:endParaRPr lang="zh-CN"/></a:p>'
            body_y = "3750000"
            body_cy = "1800000"
        else:
            title_y = "520000"
            title_sz = "3200"
            ph_type = 'title'
            align = 'l'
            sub_paras = "\n".join(
                f'<a:p><a:pPr marL="342900" indent="-228600"><a:spcBef><a:spcPts val="800"/></a:spcBef><a:buChar char="•"/></a:pPr>'
                f'<a:r><a:rPr lang="zh-CN" sz="2000"><a:solidFill><a:srgbClr val="222831"/></a:solidFill></a:rPr><a:t>{b}</a:t></a:r></a:p>'
                for b in bullets
            ) or '<a:p><a:endParaRPr lang="zh-CN"/></a:p>'
            body_y = "1650000"
            body_cy = "4550000"

        return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
       xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
       xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld>
    <p:spTree>
      <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
      <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
      <p:sp>
        <p:nvSpPr>
          <p:cNvPr id="2" name="Title 1"/>
          <p:cNvSpPr/>
          <p:nvPr><p:ph type="{ph_type}"/></p:nvPr>
        </p:nvSpPr>
        <p:spPr>
          <a:xfrm><a:off x="800000" y="{title_y}"/><a:ext cx="10592000" cy="1050000"/></a:xfrm>
          <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
        </p:spPr>
        <p:txBody>
          <a:bodyPr/>
          <a:lstStyle/>
          <a:p>
            <a:pPr algn="{align}"/>
            <a:r>
              <a:rPr lang="zh-CN" sz="{title_sz}" b="1"><a:solidFill><a:srgbClr val="1A365D"/></a:solidFill></a:rPr>
              <a:t>{title_esc}</a:t>
            </a:r>
          </a:p>
        </p:txBody>
      </p:sp>
      <p:sp>
        <p:nvSpPr>
          <p:cNvPr id="3" name="Content 2"/>
          <p:cNvSpPr/>
          <p:nvPr/>
        </p:nvSpPr>
        <p:spPr>
          <a:xfrm><a:off x="850000" y="{body_y}"/><a:ext cx="10492000" cy="{body_cy}"/></a:xfrm>
          <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
        </p:spPr>
        <p:txBody>
          <a:bodyPr wrap="square"/>
          <a:lstStyle/>
          {sub_paras}
        </p:txBody>
      </p:sp>
    </p:spTree>
  </p:cSld>
  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>
</p:sld>"""

    @staticmethod
    def _minimal_theme_xml() -> str:
        return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="MTools Clean Theme">
  <a:themeElements>
    <a:clrScheme name="MTools">
      <a:dk1><a:srgbClr val="1A202C"/></a:dk1>
      <a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>
      <a:dk2><a:srgbClr val="2D3748"/></a:dk2>
      <a:lt2><a:srgbClr val="EDF2F7"/></a:lt2>
      <a:accent1><a:srgbClr val="2B6CB0"/></a:accent1>
      <a:accent2><a:srgbClr val="319795"/></a:accent2>
      <a:accent3><a:srgbClr val="38A169"/></a:accent3>
      <a:accent4><a:srgbClr val="D69E2E"/></a:accent4>
      <a:accent5><a:srgbClr val="DD6B20"/></a:accent5>
      <a:accent6><a:srgbClr val="805AD5"/></a:accent6>
      <a:hlink><a:srgbClr val="3182CE"/></a:hlink>
      <a:folHlink><a:srgbClr val="5A67D8"/></a:folHlink>
    </a:clrScheme>
    <a:fontScheme name="MToolsFonts">
      <a:majorFont><a:latin typeface="Calibri"/><a:ea typeface="PingFang SC"/><a:cs typeface=""/></a:majorFont>
      <a:minorFont><a:latin typeface="Calibri"/><a:ea typeface="PingFang SC"/><a:cs typeface=""/></a:minorFont>
    </a:fontScheme>
    <a:fmtScheme name="MToolsFmt">
      <a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>
      <a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="25400"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>
      <a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>
      <a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>
    </a:fmtScheme>
  </a:themeElements>
</a:theme>"""
