# -*- coding: utf-8 -*-
"""纯 Python Word (.docx) 文档服务模块。

基于 mammoth + Python 标准库 zipfile / xml.etree.ElementTree / html.parser，
零 C 扩展依赖，支持 DOCX 转 Markdown / HTML / 纯文本、内嵌原图提取与元数据隐私清理。
"""

from __future__ import annotations

import html
import re
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional


class _HtmlToMarkdownParser(HTMLParser):
    """轻量 HTML → Markdown 转换器（支持标题、列表、粗斜体、代码、链接、表格）。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._list_stack: list[tuple[str, int]] = []
        self._in_pre = False
        self._in_code = False
        self._in_link: Optional[str] = None
        self._table_rows: list[list[str]] = []
        self._current_row: list[str] = []
        self._in_cell = False
        self._cell_parts: list[str] = []

    def _emit(self, text: str) -> None:
        if self._in_cell:
            self._cell_parts.append(text)
        else:
            self.parts.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        attr_map = dict(attrs)
        t = tag.lower()
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(t[1])
            self._emit(f"\n\n{'#' * level} ")
        elif t == "p":
            if not self._list_stack and not self._in_cell:
                self._emit("\n\n")
        elif t == "br":
            self._emit("  \n" if not self._in_cell else " ")
        elif t in ("strong", "b"):
            self._emit("**")
        elif t in ("em", "i"):
            self._emit("*")
        elif t == "pre":
            self._in_pre = True
            self._emit("\n\n```\n")
        elif t == "code":
            self._in_code = True
            if not self._in_pre:
                self._emit("`")
        elif t == "a":
            self._in_link = attr_map.get("href") or ""
            self._emit("[")
        elif t == "ul":
            self._list_stack.append(("ul", 0))
            self._emit("\n")
        elif t == "ol":
            self._list_stack.append(("ol", 0))
            self._emit("\n")
        elif t == "li":
            indent = "  " * max(0, len(self._list_stack) - 1)
            if self._list_stack:
                kind, idx = self._list_stack[-1]
                idx += 1
                self._list_stack[-1] = (kind, idx)
                marker = f"{idx}. " if kind == "ol" else "- "
            else:
                marker = "- "
            self._emit(f"\n{indent}{marker}")
        elif t == "blockquote":
            self._emit("\n\n> ")
        elif t == "table":
            self._table_rows = []
        elif t == "tr":
            self._current_row = []
        elif t in ("td", "th"):
            self._in_cell = True
            self._cell_parts = []
        elif t == "img":
            alt = attr_map.get("alt") or "image"
            src = attr_map.get("src") or ""
            if src and not src.startswith("data:"):
                self._emit(f"![{alt}]({src})")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._emit("\n\n")
        elif t == "p":
            if not self._list_stack and not self._in_cell:
                self._emit("\n")
        elif t in ("strong", "b"):
            self._emit("**")
        elif t in ("em", "i"):
            self._emit("*")
        elif t == "pre":
            self._in_pre = False
            self._emit("\n```\n\n")
        elif t == "code":
            if not self._in_pre:
                self._emit("`")
            self._in_code = False
        elif t == "a":
            href = self._in_link or ""
            self._emit(f"]({href})")
            self._in_link = None
        elif t in ("ul", "ol"):
            if self._list_stack:
                self._list_stack.pop()
            if not self._list_stack:
                self._emit("\n\n")
        elif t in ("td", "th"):
            cell = re.sub(r"\s+", " ", "".join(self._cell_parts)).strip().replace("|", "\\|")
            self._current_row.append(cell)
            self._in_cell = False
            self._cell_parts = []
        elif t == "tr":
            if self._current_row:
                self._table_rows.append(self._current_row)
            self._current_row = []
        elif t == "table":
            if self._table_rows:
                cols = max(len(r) for r in self._table_rows)
                lines: list[str] = []
                for idx, row in enumerate(self._table_rows):
                    padded = row + [""] * (cols - len(row))
                    lines.append("| " + " | ".join(padded) + " |")
                    if idx == 0:
                        lines.append("| " + " | ".join(["---"] * cols) + " |")
                self._emit("\n\n" + "\n".join(lines) + "\n\n")
            self._table_rows = []

    def handle_data(self, data: str) -> None:
        if self._in_pre:
            self._emit(data)
        else:
            self._emit(data)

    def get_markdown(self) -> str:
        raw = "".join(self.parts)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def html_to_markdown(html_text: str) -> str:
    parser = _HtmlToMarkdownParser()
    parser.feed(html_text)
    parser.close()
    return parser.get_markdown()


class DocxService:
    """纯 Python Word (.docx) 文档工具服务。"""

    @staticmethod
    def _ensure_docx(docx_path: Path) -> Path:
        path = Path(docx_path)
        if not path.is_file():
            raise FileNotFoundError(f"DOCX 文件不存在: {path}")
        if not zipfile.is_zipfile(path):
            raise ValueError(f"不是有效的 .docx 文件（仅支持 OOXML .docx 格式）: {path.name}")
        return path

    def get_info(self, docx_path: Path) -> dict[str, Any]:
        """读取 DOCX 结构统计与文档元数据。"""
        path = self._ensure_docx(docx_path)
        metadata: dict[str, str] = {}
        paragraphs = 0
        tables = 0
        media_files: list[str] = []

        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            media_files = [n for n in names if n.startswith("word/media/") and not n.endswith("/")]
            if "word/document.xml" in names:
                doc_root = ET.fromstring(zf.read("word/document.xml"))
                w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                paragraphs = len(doc_root.findall(f".//{w_ns}p"))
                tables = len(doc_root.findall(f".//{w_ns}tbl"))
            for prop_name in ("docProps/core.xml", "docProps/app.xml"):
                if prop_name in names:
                    try:
                        root = ET.fromstring(zf.read(prop_name))
                        for elem in root:
                            tag = elem.tag.split("}", 1)[-1]
                            val = (elem.text or "").strip()
                            if val:
                                metadata[tag] = val
                    except ET.ParseError:
                        pass

        return {
            "path": str(path),
            "name": path.name,
            "size_bytes": path.stat().st_size,
            "paragraph_count": paragraphs,
            "table_count": tables,
            "image_count": len(media_files),
            "metadata": metadata,
        }

    def to_html(
        self,
        docx_path: Path,
        output_path: Optional[Path] = None,
        *,
        standalone: bool = True,
    ) -> str:
        """将 DOCX 转换为干净的 HTML。"""
        import mammoth

        path = self._ensure_docx(docx_path)
        with open(path, "rb") as f:
            result = mammoth.convert_to_html(f)
        body = result.value or ""
        if standalone:
            title = html.escape(path.stem)
            out_text = (
                "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n"
                "  <meta charset=\"utf-8\">\n"
                f"  <title>{title}</title>\n"
                "  <style>body{max-width:820px;margin:40px auto;padding:0 20px;"
                "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
                "line-height:1.7;color:#1f2937}table{border-collapse:collapse;width:100%}"
                "td,th{border:1px solid #d1d5db;padding:6px 10px}img{max-width:100%}</style>\n"
                f"</head>\n<body>\n{body}\n</body>\n</html>\n"
            )
        else:
            out_text = body

        if output_path is not None:
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(out_text, encoding="utf-8")
        return out_text

    def to_markdown(
        self,
        docx_path: Path,
        output_path: Optional[Path] = None,
    ) -> str:
        """将 DOCX 转换为 Markdown。"""
        import mammoth

        path = self._ensure_docx(docx_path)
        with open(path, "rb") as f:
            result = mammoth.convert_to_html(f)
        md = html_to_markdown(result.value or "")
        if output_path is not None:
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(md, encoding="utf-8")
        return md

    def to_text(
        self,
        docx_path: Path,
        output_path: Optional[Path] = None,
    ) -> str:
        """提取 DOCX 纯文本。"""
        import mammoth

        path = self._ensure_docx(docx_path)
        with open(path, "rb") as f:
            result = mammoth.extract_raw_text(f)
        text = (result.value or "").strip()
        if output_path is not None:
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        return text

    def extract_images(self, docx_path: Path, output_dir: Path) -> list[Path]:
        """批量提取 DOCX 中嵌入的原始高清图片 (`word/media/*`)。"""
        path = self._ensure_docx(docx_path)
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        extracted: list[Path] = []
        with zipfile.ZipFile(path, "r") as zf:
            for member in zf.namelist():
                if member.startswith("word/media/") and not member.endswith("/"):
                    filename = Path(member).name
                    target = out_dir / f"{path.stem}_{filename}"
                    target.write_bytes(zf.read(member))
                    extracted.append(target)
        return extracted

    def strip_metadata(self, docx_path: Path, output_path: Path) -> dict[str, Any]:
        """清除 DOCX 中的作者、公司、修订时间等隐私元数据，其余内容逐字节保留。"""
        path = self._ensure_docx(docx_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        core_clean = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"/>'
        ).encode("utf-8")
        app_clean = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"/>'
        ).encode("utf-8")

        cleaned_files: list[str] = []
        import os as _os
        import re as _re
        import uuid as _uuid

        tmp_out = out.with_name(f".{out.name}.{_os.getpid()}.{_uuid.uuid4().hex[:8]}.tmp")
        removed_custom = False
        try:
            with zipfile.ZipFile(path, "r") as zin:
                has_custom = any(item.filename == "docProps/custom.xml" for item in zin.infolist())
                with zipfile.ZipFile(tmp_out, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                    for item in zin.infolist():
                        if item.filename == "docProps/core.xml":
                            zout.writestr(item.filename, core_clean)
                            cleaned_files.append(item.filename)
                        elif item.filename == "docProps/app.xml":
                            zout.writestr(item.filename, app_clean)
                            cleaned_files.append(item.filename)
                        elif item.filename == "docProps/custom.xml":
                            cleaned_files.append(item.filename)
                            removed_custom = True
                            continue
                        elif has_custom and item.filename == "[Content_Types].xml":
                            raw_xml = zin.read(item.filename).decode("utf-8", errors="replace")
                            patched = _re.sub(
                                r'<Override\b[^>]*PartName="/docProps/custom\.xml"[^>]*/>\s*',
                                "",
                                raw_xml,
                                flags=_re.IGNORECASE,
                            )
                            zout.writestr(item, patched.encode("utf-8"))
                        elif has_custom and item.filename == "_rels/.rels":
                            raw_xml = zin.read(item.filename).decode("utf-8", errors="replace")
                            patched = _re.sub(
                                r'<Relationship\b[^>]*Target="/?docProps/custom\.xml"[^>]*/>\s*',
                                "",
                                raw_xml,
                                flags=_re.IGNORECASE,
                            )
                            zout.writestr(item, patched.encode("utf-8"))
                        else:
                            zout.writestr(item, zin.read(item.filename))
            _os.replace(tmp_out, out)
        except Exception:
            tmp_out.unlink(missing_ok=True)
            raise

        return {
            "output_path": str(out),
            "cleaned_entries": cleaned_files,
        }
