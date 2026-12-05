"""Tests for pure-Python PdfService, DocxService, PdfToolView, and DocxToolView."""

import asyncio
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import flet as ft
from PIL import Image

from services import ConfigService
from services.docx_service import DocxService, html_to_markdown
from services.pdf_service import PdfService, parse_page_ranges
from views.others.docx_tool_view import DocxToolView
from views.others.pdf_tool_view import PdfToolView


def _make_sample_pdf(path: Path, pages: int = 3, color=(200, 220, 240)) -> Path:
    imgs = [Image.new("RGB", (200, 260), (color[0], color[1], max(0, color[2] - i * 30))) for i in range(pages)]
    imgs[0].save(str(path), "PDF", save_all=True, append_images=imgs[1:])
    for im in imgs:
        im.close()
    return path


def _make_sample_docx(path: Path, img_path: Path) -> Path:
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        "</Relationships>"
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        "<w:p><w:pPr><w:pStyle w:val=\"Heading1\"/></w:pPr><w:r><w:t>测试标题</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Hello MTools World</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:creator>SecretAuthor</dc:creator>"
        "</cp:coreProperties>"
    )
    app_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
        "<Company>SecretCorp</Company>"
        "</Properties>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", doc_xml)
        zf.writestr("docProps/core.xml", core_xml)
        zf.writestr("docProps/app.xml", app_xml)
        zf.writestr("word/media/image1.png", img_path.read_bytes())
    return path


class DocumentToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp)
        self.enterContext(patch.object(ConfigService, "_get_config_dir", return_value=self.root))
        self.enterContext(patch.object(ConfigService, "_get_default_data_dir", return_value=self.root))
        self.enterContext(patch.object(ft.Control, "update", lambda *args: None))
        self.config = ConfigService()
        self.page = SimpleNamespace(update=Mock(), run_task=Mock(), show_dialog=Mock(), pop_dialog=Mock())

    def test_parse_page_ranges(self):
        self.assertEqual(parse_page_ranges("1-3, 5", 6), [0, 1, 2, 4])
        with self.assertRaises(ValueError):
            parse_page_ranges("1-9", 5)

    def test_pdf_service_all_operations(self):
        svc = PdfService()
        p1 = _make_sample_pdf(self.root / "a.pdf", pages=2)
        p2 = _make_sample_pdf(self.root / "b.pdf", pages=3)

        merged = svc.merge([p1, p2], self.root / "merged.pdf")
        info = svc.get_info(merged)
        self.assertEqual(info["page_count"], 5)

        split_dir = self.root / "split"
        parts = svc.split(merged, split_dir, every_n=2)
        self.assertEqual(len(parts), 3)

        extracted = svc.split(merged, split_dir, page_ranges="2-4")
        self.assertEqual(svc.get_info(extracted[0])["page_count"], 3)

        deleted = svc.delete_pages(merged, self.root / "deleted.pdf", "1, 5")
        self.assertEqual(svc.get_info(deleted)["page_count"], 3)

        rotated = svc.rotate_pages(merged, self.root / "rotated.pdf", angle=90, page_ranges="1")
        self.assertEqual(svc.get_info(rotated)["page_count"], 5)

        enc = svc.encrypt(merged, self.root / "enc.pdf", "pass123")
        self.assertTrue(svc.get_info(enc)["is_encrypted"])
        dec = svc.decrypt(enc, self.root / "dec.pdf", "pass123")
        self.assertFalse(svc.get_info(dec)["is_encrypted"])
        self.assertEqual(svc.get_info(dec)["page_count"], 5)

        wm = svc.add_watermark(merged, self.root / "wm.pdf", "CONFIDENTIAL")
        self.assertEqual(svc.get_info(wm)["page_count"], 5)

        imgs_out = svc.extract_images(p1, self.root / "pdf_imgs")
        self.assertTrue(len(imgs_out) >= 1)

        img1 = self.root / "img1.png"
        Image.new("RGBA", (120, 90), (255, 0, 0, 200)).save(img1)
        from_imgs = svc.images_to_pdf([img1], self.root / "from_imgs.pdf")
        self.assertEqual(svc.get_info(from_imgs)["page_count"], 1)

    def test_docx_service_all_operations(self):
        img = self.root / "embed.png"
        Image.new("RGB", (32, 32), (0, 128, 255)).save(img)
        docx_path = _make_sample_docx(self.root / "sample.docx", img)
        svc = DocxService()

        info = svc.get_info(docx_path)
        self.assertEqual(info["paragraph_count"], 2)
        self.assertEqual(info["image_count"], 1)
        self.assertEqual(info["metadata"].get("creator"), "SecretAuthor")

        md = svc.to_markdown(docx_path, self.root / "sample.md")
        self.assertIn("测试标题", md)
        self.assertIn("Hello MTools World", md)

        html_out = svc.to_html(docx_path, self.root / "sample.html")
        self.assertIn("<!DOCTYPE html>", html_out)
        self.assertIn("Hello MTools World", html_out)

        txt_out = svc.to_text(docx_path)
        self.assertIn("Hello MTools World", txt_out)

        imgs = svc.extract_images(docx_path, self.root / "docx_imgs")
        self.assertEqual(len(imgs), 1)
        self.assertTrue(imgs[0].exists())

        clean_path = self.root / "clean.docx"
        svc.strip_metadata(docx_path, clean_path)
        clean_info = svc.get_info(clean_path)
        self.assertNotIn("creator", clean_info["metadata"])
        self.assertNotIn("Company", clean_info["metadata"])
        self.assertIn("Hello MTools World", svc.to_text(clean_path))

        self.assertIn("| A | B |", html_to_markdown("<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"))

    def test_pdf_and_docx_views(self):
        p1 = _make_sample_pdf(self.root / "v1.pdf", pages=1)
        p2 = _make_sample_pdf(self.root / "v2.pdf", pages=1)
        img = self.root / "vimg.png"
        Image.new("RGB", (40, 40), (10, 20, 30)).save(img)

        pdf_view = PdfToolView(self.page, self.config)
        self.assertTrue(pdf_view.process_button.disabled)
        pdf_view.add_files([p1, p2])
        self.assertEqual(pdf_view.mode_dropdown.value, "merge")
        self.assertFalse(pdf_view.process_button.disabled)
        asyncio.run(pdf_view._on_process_click(None))
        self.assertIn("已合并", pdf_view.preview_text.value)

        pdf_view.add_files([img])
        self.assertEqual(pdf_view.mode_dropdown.value, "images_to_pdf")

        docx_path = _make_sample_docx(self.root / "v.docx", img)
        docx_view = DocxToolView(self.page, self.config)
        self.assertTrue(docx_view.process_button.disabled)
        docx_view.add_files([docx_path])
        self.assertFalse(docx_view.process_button.disabled)
        asyncio.run(docx_view._on_process_click(None))
        self.assertIn("Hello MTools World", docx_view.preview_field.value)
