"""Tests for Batch 5/6 dev tools, file tools, workflow, hotkey OCR+translate, registry, and MCP."""

import asyncio
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import flet as ft
from PIL import Image

from services import ConfigService, EncodingService
from services.dev_extra_service import DevExtraService
from services.file_tools_service import FileToolsService
from services.global_hotkey_service import GlobalHotkeyService
from services.workflow_service import WorkflowService
from utils.tool_metadata import clear_registry, get_tool
from utils.tool_registry import register_all_tools
from views.dev_tools.curl_convert_view import CurlConvertView
from views.dev_tools.dev_tools_view import DevToolsView
from views.dev_tools.http_client_view import HttpClientView
from views.dev_tools.json_to_code_view import JsonToCodeView
from views.dev_tools.ssl_cert_view import SslCertView
from views.dev_tools.subnet_calc_view import SubnetCalcView
from views.others.batch_rename_view import BatchRenameView
from views.others.file_hash_view import FileHashView
from views.others.others_view import OthersView
from views.others.workflow_view import WorkflowView
from views.settings_view import SettingsView


def _generate_test_pem() -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mtools.test")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("mtools.test")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")


class NewDevAndOthersToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp)
        self.enterContext(patch.object(ConfigService, "_get_config_dir", return_value=self.root))
        self.enterContext(patch.object(ConfigService, "_get_default_data_dir", return_value=self.root))
        self.enterContext(patch.object(ft.Control, "update", lambda *args: None))
        self.config = ConfigService()
        self.page = SimpleNamespace(
            update=Mock(),
            run_task=Mock(),
            show_dialog=Mock(),
            pop_dialog=Mock(),
            window=SimpleNamespace(width=1200, height=800),
            controls=[],
        )

    def test_dev_extra_service_and_http_curl_import(self):
        svc = DevExtraService()

        # SSL cert
        pem = _generate_test_pem()
        cert_info = svc.parse_pem_certificate(pem)
        self.assertEqual(cert_info["common_name"], "mtools.test")
        self.assertFalse(cert_info["is_expired"])
        self.assertIn("mtools.test", cert_info["san"])

        # Subnet
        sub = svc.calculate_subnet("192.168.10.5/24")
        self.assertEqual(sub["network"], "192.168.10.0")
        self.assertEqual(sub["usable_hosts"], 254)
        self.assertEqual(len(svc.split_subnet("192.168.10.0/24", 26)), 4)
        self.assertTrue(svc.check_ip_in_subnet("192.168.10.99", "192.168.10.0/24")["in_subnet"])
        self.assertFalse(svc.check_ip_in_subnet("10.0.0.1", "192.168.10.0/24")["in_subnet"])

        # JSON to code
        sample_json = '{"id": 1, "name": "MTools", "items": [{"code": "a"}, {"code": "b", "note": null}]}'
        for target in ("typescript", "python_dataclass", "python_pydantic", "go", "java"):
            code = svc.json_to_code(sample_json, target=target, root_name="ToolInfo")
            self.assertIn("ToolInfo", code)

        # cURL convert & HTTP Client import
        curl_cmd = 'curl -X POST "https://api.example.com/v1/echo" -H "Authorization: Bearer abc" -d \'{"hello":"world"}\''
        py_code = svc.curl_to_code(curl_cmd, target="python_httpx")
        self.assertIn("httpx.Client", py_code)
        self.assertIn("https://api.example.com/v1/echo", py_code)

        http_view = HttpClientView(self.page, self.config)
        http_view.import_curl_command(curl_cmd)
        self.assertEqual(http_view.method_dropdown.current.value, "POST")
        self.assertEqual(http_view.url_input.current.value, "https://api.example.com/v1/echo")
        self.assertIn("Authorization: Bearer abc", http_view.headers_input.current.value)
        self.assertIn('"hello": "world"', http_view.body_json_input.current.value)

    def test_file_tools_rename_swap_undo_hashes_and_dups(self):
        f1 = self.root / "a.txt"
        f2 = self.root / "b.txt"
        f3 = self.root / "dup_a.txt"
        f1.write_text("alpha", encoding="utf-8")
        f2.write_text("beta", encoding="utf-8")
        f3.write_text("alpha", encoding="utf-8")

        # Swap collision test: a->b, b->a via find/replace? Better: prefix + undo
        plan = FileToolsService.preview_batch_rename([f1, f2], prefix="pre_", numbering=True)
        self.assertFalse(any(p["conflict"] for p in plan))
        res = FileToolsService.execute_batch_rename(plan)
        self.assertEqual(res["count"], 2)
        self.assertTrue((self.root / "pre_a_001.txt").exists())
        self.assertFalse(f1.exists())

        undo = FileToolsService.undo_batch_rename(res["renamed"])
        self.assertEqual(undo["restored"], 2)
        self.assertTrue(f1.exists())

        hashes = FileToolsService.compute_file_hashes(f1)
        self.assertIn("sha256", hashes["hashes"])
        dups = FileToolsService.find_duplicate_files([self.root])
        self.assertEqual(dups["duplicate_groups"], 1)
        self.assertEqual(dups["groups"][0]["count"], 2)

    def test_workflow_service_end_to_end(self):
        img = self.root / "wf.png"
        Image.new("RGB", (320, 240), (120, 180, 220)).save(img)
        wf = WorkflowService(self.config)
        presets = wf.list_presets()
        self.assertTrue(len(presets) >= 3)

        saved = wf.save_preset("自定义流", "测试", [{"tool_id": "image.resize", "params": {"width": 160}}])
        self.assertEqual(saved["name"], "自定义流")
        self.assertTrue(wf.delete_preset("自定义流"))

        out_dir = self.root / "wf_out"
        res = wf.run_workflow(
            [
                {"tool_id": "image.resize", "params": {"width": 160, "keep_aspect": True}},
                {"tool_id": "image.format", "params": {"target_format": "webp", "quality": "high"}},
            ],
            [img],
            output_dir=out_dir,
        )
        self.assertEqual(res["steps_executed"], 2)
        out_file = Path(res["output_files"][0])
        self.assertTrue(out_file.exists())
        self.assertEqual(out_file.suffix, ".webp")

    def test_global_hotkey_ocr_translate_and_settings_ui(self):
        svc = GlobalHotkeyService(self.config, self.page)
        copied = []
        notified = []
        svc._capture_and_ocr_region = Mock(return_value={
            "full_text": "Hello world", "blocks": [{"src_text": "Hello world"}],
            "orig_rgb": Image.new("RGB", (120, 40)), "region_px": (0, 0, 120, 40), "scale": 1,
        })
        svc._copy_to_clipboard = lambda txt: (copied.append(txt), True)[1]
        svc._show_notification = lambda msg: notified.append(msg)

        with (
            patch("services.translate_service.TranslateService.translate_batch", AsyncMock(return_value=["你好世界"])),
            patch("utils.screen_translate_overlay.render_inplace_translated_image"),
            patch("utils.screen_translate_overlay.show_screen_translate_overlay", return_value=False) as overlay,
        ):
            with patch("threading.Thread") as thread_cls:
                def _run_inline(target=None, daemon=None):
                    return SimpleNamespace(start=target)
                thread_cls.side_effect = _run_inline
                svc._trigger_ocr_translate()

        overlay.assert_called_once()
        self.assertEqual(copied, ["你好世界"])
        self.assertTrue(any("已翻译" in m for m in notified))

        sv = SettingsView(self.page, self.config)
        sv._build_hotkey_section()
        self.assertTrue(hasattr(sv, "ocr_tr_hotkey_switch"))
        self.assertTrue(hasattr(sv, "ocr_tr_lang_dropdown"))

    def test_dev_and_others_views_drop_parity_and_sub_views(self):
        SslCertView(self.page, self.config)
        SubnetCalcView(self.page, self.config)
        JsonToCodeView(self.page, self.config)
        CurlConvertView(self.page, self.config)
        BatchRenameView(self.page, self.config)
        FileHashView(self.page, self.config)
        WorkflowView(self.page, self.config)

        parent = ft.Container()
        dev_view = DevToolsView(self.page, self.config, EncodingService(), parent)
        dev_grid = dev_view._feature_grid
        self.assertEqual(len(dev_grid.controls), len(dev_view._drop_tool_map))
        for tname in ("ssl_cert", "subnet_calc", "json_to_code", "curl_convert"):
            dev_view.open_tool(tname)
            self.assertEqual(dev_view.current_sub_view_type, tname)
            dev_view._back_to_main()

        others_view = OthersView(self.page, self.config, parent)
        others_grid = others_view._feature_grid
        self.assertEqual(len(others_grid.controls), len(others_view._drop_tool_map))
        for tname in ("pdf_tool", "docx_tool", "batch_rename", "file_hash", "workflow"):
            others_view.open_tool(tname)
            self.assertEqual(others_view.current_sub_view_type, tname)
            others_view._restore_main_view()

    def test_tool_registry_and_full_mcp_codegen_and_handlers(self):
        clear_registry()
        register_all_tools()
        import mcp_server.app  # noqa: F401 - validates register_atomic exec() for all 85 tools
        from mcp_server.action_guides import TOOL_GUIDES
        from mcp_server.capabilities import all_tool_count
        from mcp_server.handlers import call_handler
        from mcp_server.runtime import init_runtime
        from mcp_server.tool_ids import TOOL_ID_MAP

        init_runtime(self.config)
        self.assertEqual(all_tool_count(), 169)
        new_tool_ids = (
            "image.face_blur", "image.qrcode_decode", "image.doc_scan", "image.app_icon",
            "image.screenshot_beautify", "image.dedup",
            "audio.edit",
            "video.silence_remove", "video.trim_merge", "video.to_gif", "video.media_info",
            "dev.ssl_cert", "dev.subnet_calc", "dev.json_to_code", "dev.curl_convert",
            "others.pdf_tool", "others.docx_tool", "others.batch_rename", "others.file_hash", "others.workflow",
        )
        for tid in TOOL_ID_MAP:
            self.assertIn(tid, TOOL_GUIDES, msg=f"Missing TOOL_GUIDES entry for {tid}")
        for tid in new_tool_ids:
            self.assertIn(tid, TOOL_ID_MAP, msg=f"Missing TOOL_ID_MAP entry for {tid}")
            self.assertIsNotNone(get_tool(tid), msg=f"Missing tool_registry entry for {tid}")

        # Exercise new MCP handlers
        self.assertTrue(json.loads(call_handler("mtools_dev", action="subnet_calc", cidr="10.0.0.0/24"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="json_to_code", text='{"a":1}', code_target="typescript"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="curl_convert", text="curl https://example.com", code_target="python_httpx"))["ok"])

        img = self.root / "mcp.png"
        Image.new("RGB", (64, 64), (20, 100, 200)).save(img)
        self.assertTrue(json.loads(call_handler("mtools_image", action="screenshot_beautify", input_path=str(img), output_path=str(self.root / "b.png")))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_image", action="face_blur", input_path=str(img), output_path=str(self.root / "fb.png"), boxes_json="[[0,0,20,20]]"))["ok"])

        pdf_p = self.root / "m.pdf"
        Image.new("RGB", (100, 120), (255, 255, 255)).save(pdf_p, "PDF")
        self.assertTrue(json.loads(call_handler("mtools_others", action="pdf_tool", pdf_action="info", input_path=str(pdf_p)))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_others", action="file_hash", hash_action="checksum", input_path=str(img)))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_others", action="batch_rename", input_paths=str(img), prefix="pre_", dry_run=True))["ok"])
