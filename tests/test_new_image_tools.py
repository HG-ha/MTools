"""Tests for ImageExtraService, 6 new image views, and ImageView parity."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import flet as ft
import qrcode
from PIL import Image, ImageDraw

from components.model_controls import _model_ids
from services import ConfigService, ImageService
from services.image_extra_service import ImageExtraService
from views.image.app_icon_view import AppIconGeneratorView
from views.image.doc_scan_view import ImageDocScanView
from views.image.face_blur_view import ImageFaceBlurView
from views.image.image_dedup_view import ImageDedupView
from views.image.image_view import ImageView
from views.image.qrcode_decode_view import QRCodeDecodeView
from views.image.screenshot_beautify_view import ScreenshotBeautifyView


class NewImageToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp)
        self.enterContext(patch.object(ConfigService, "_get_config_dir", return_value=self.root))
        self.enterContext(patch.object(ConfigService, "_get_default_data_dir", return_value=self.root))
        self.enterContext(patch.object(ft.Control, "update", lambda *args: None))
        self.enterContext(patch("components.model_controls.get_model_store", return_value=Mock(catalog={})))
        self.config = ConfigService()
        self.img_svc = ImageService(self.config)
        self.page = SimpleNamespace(update=Mock(), run_task=Mock(), show_dialog=Mock(), pop_dialog=Mock())

    def test_qr_generate_and_decode_roundtrip(self):
        qr_path = self.root / "qr.png"
        qrcode.make("https://github.com/HG-ha/MTools").save(qr_path)
        svc = ImageExtraService()
        decoded = svc.decode_qrcodes(qr_path)
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0]["text"], "https://github.com/HG-ha/MTools")

    def test_blur_scan_icons_beautify_and_dedup(self):
        svc = ImageExtraService()

        # 1. Blur styles
        sample = self.root / "photo.png"
        img = Image.new("RGB", (240, 180), (40, 120, 200))
        ImageDraw.Draw(img).rectangle([50, 40, 140, 130], fill=(240, 200, 180))
        img.save(sample)
        for style in ("gaussian", "mosaic", "emoji", "solid"):
            out = svc.blur_regions(sample, self.root / f"blur_{style}.png", [(50, 40, 90, 90)], style=style)
            self.assertTrue(out.exists())

        # 2. Doc scan
        doc_photo = self.root / "doc.png"
        doc_im = Image.new("RGB", (400, 300), (40, 40, 40))
        ImageDraw.Draw(doc_im).rectangle([40, 30, 360, 270], fill=(245, 245, 245))
        ImageDraw.Draw(doc_im).text((80, 100), "MTOOLS SCAN", fill=(20, 20, 20))
        doc_im.save(doc_photo)
        res = svc.scan_document(doc_photo, self.root / "doc_scan.png", auto_crop=True, enhance_mode="shadow_remove")
        self.assertTrue(Path(res["output_path"]).exists())

        # 3. App icons
        icon_out = svc.generate_app_icons(
            sample,
            self.root / "icons_out",
            targets=("ico", "icns", "png_pack"),
            corner_radius_ratio=0.18,
            padding_ratio=0.05,
        )
        suffixes = {p.suffix for p in icon_out}
        self.assertIn(".ico", suffixes)
        self.assertIn(".icns", suffixes)
        self.assertIn(".png", suffixes)

        # 4. Screenshot beautify
        shot_out = svc.beautify_screenshot(sample, self.root / "beautified.png", gradient="ocean", aspect_ratio="16:9")
        self.assertTrue(shot_out.exists())
        with Image.open(shot_out) as b_im:
            self.assertGreater(b_im.width, 240)

        # 5. Dedup clustering
        dup1 = self.root / "dup1.png"
        dup2 = self.root / "dup2.png"
        other = self.root / "other.png"
        img.save(dup1)
        img.resize((200, 150)).save(dup2)
        other_im = Image.new("RGB", (240, 180), (255, 255, 255))
        ImageDraw.Draw(other_im).line([(0, 0), (239, 179)], fill=(0, 0, 0), width=12)
        other_im.save(other)
        groups = svc.find_similar_images([dup1, dup2, other], max_distance=6)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["count"], 2)

    def test_new_image_views_and_drop_parity(self):
        sample = self.root / "s.png"
        Image.new("RGB", (100, 100), (10, 120, 200)).save(sample)
        qr = self.root / "q.png"
        qrcode.make("hello-mtools").save(qr)

        fbv = ImageFaceBlurView(self.page, self.config, self.img_svc)
        self.assertTrue(len(_model_ids(fbv)) == 1)
        fbv.detect_mode_dropdown.value = "manual"
        fbv._on_detect_mode_select(None)
        self.assertEqual(_model_ids(fbv), [])
        fbv.add_files([sample])
        self.assertFalse(fbv.process_button.disabled)

        qdv = QRCodeDecodeView(self.page, self.config, self.img_svc)
        qdv.add_files([qr])
        asyncio.run(qdv._on_decode_click(None))
        self.assertIn("hello-mtools", qdv.result_field.value)

        dsv = ImageDocScanView(self.page, self.config, self.img_svc)
        dsv.add_files([sample])
        self.assertFalse(dsv.process_button.disabled)

        aiv = AppIconGeneratorView(self.page, self.config, self.img_svc)
        aiv.add_files([sample])
        self.assertFalse(aiv.generate_button.disabled)

        sbv = ScreenshotBeautifyView(self.page, self.config, self.img_svc)
        sbv.add_files([sample])
        self.assertFalse(sbv.export_button.disabled)
        sbv.cleanup()

        ddv = ImageDedupView(self.page, self.config, self.img_svc)
        ddv.add_files([sample])
        self.assertFalse(ddv.scan_button.disabled)

        parent = ft.Container()
        iv = ImageView(self.page, self.config, self.img_svc, parent)
        grid = iv.content.controls[0]
        self.assertEqual(len(grid.controls), len(iv._drop_tool_map))
        for tool_name in ("face_blur", "qrcode_decode", "doc_scan", "app_icon", "screenshot_beautify", "dedup"):
            iv.open_tool(tool_name)
            self.assertIsNotNone(iv.current_sub_view)
            iv._back_to_main()
            self.assertIsNone(iv.current_sub_view)
