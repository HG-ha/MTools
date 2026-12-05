# -*- coding: utf-8 -*-
"""Comprehensive tests for the +27 zero-dependency Pro tools across Dev/Image/Media/Others, UI parity, registry, and MCP."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import flet as ft
import httpx
from PIL import Image, ImageDraw

from services import (
    ConfigService,
    DevOpsService,
    DevProService,
    EncodingService,
    FFmpegService,
    ImageProService,
    ImageService,
    LocalStaticServer,
    MediaProService,
    OthersProService,
    SnippetVault,
    WebhookCaptureServer,
)
from utils.tool_metadata import clear_registry, get_tool
from utils.tool_registry import register_all_tools
from views.dev_tools.config_gen_view import ConfigGenView
from views.dev_tools.dev_tools_view import DevToolsView
from views.dev_tools.docker_convert_view import DockerConvertView
from views.dev_tools.http_bench_view import HttpBenchView
from views.dev_tools.id_inspector_view import IdInspectorView
from views.dev_tools.local_server_view import LocalServerView
from views.dev_tools.log_analyzer_view import LogAnalyzerView
from views.dev_tools.sqlite_viewer_view import SqliteViewerView
from views.dev_tools.totp_tool_view import TotpToolView
from views.dev_tools.unicode_inspector_view import UnicodeInspectorView
from views.dev_tools.web_css_tool_view import WebCssToolView
from views.dev_tools.webhook_inspector_view import WebhookInspectorView
from views.image.blind_watermark_view import BlindWatermarkView
from views.image.image_diff_view import ImageDiffView
from views.image.image_filter_view import ImageFilterView
from views.image.image_palette_view import ImagePaletteView
from views.image.image_view import ImageView
from views.image.social_ascii_view import SocialAsciiView
from views.media.audio_effects_view import AudioEffectsView
from views.media.media_view import MediaView
from views.media.subtitle_tool_view import SubtitleToolView
from views.media.video_bgm_mix_view import VideoBgmMixView
from views.media.video_transform_view import VideoTransformView
from views.others.archive_tool_view import ArchiveToolView
from views.others.dir_sync_view import DirSyncView
from views.others.disk_analyzer_view import DiskAnalyzerView
from views.others.file_encrypt_view import FileEncryptView
from views.others.others_view import OthersView
from views.others.pii_redact_view import PiiRedactView
from views.others.snippet_vault_view import SnippetVaultView
from views.others.unit_calc_view import UnitCalcView


class ProSuite27ToolsTests(unittest.TestCase):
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
            services=[],
        )

    def test_dev_pro_services_sqlite_server_webhook_bench_totp(self):
        # 1. SQLite
        db = DevProService.sqlite_create_sample(self.root / "demo.db")
        insp = DevProService.sqlite_inspect(db)
        self.assertEqual(insp["table_count"], 2)
        q = DevProService.sqlite_query(db, "SELECT name FROM users ORDER BY id")
        self.assertEqual([r[0] for r in q["rows"]], ["Alice", "Bob", "Charlie"])
        self.assertIn("INSERT INTO", DevProService.sqlite_export_table(db, "users", "sql"))

        # 2. LocalStaticServer + HTTP Bench against local server (no external network!)
        serve_dir = self.root / "www"
        serve_dir.mkdir()
        (serve_dir / "hello.txt").write_text("hi-mtools", encoding="utf-8")
        srv = LocalStaticServer()
        try:
            info = srv.start(serve_dir, host="127.0.0.1", port=0, cors=True)
            self.assertTrue(srv.is_running)
            r = httpx.get(f"http://127.0.0.1:{info['port']}/hello.txt", timeout=5.0)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.text, "hi-mtools")
            self.assertEqual(r.headers.get("access-control-allow-origin"), "*")

            # 4. HTTP Bench against local server
            bench = DevProService.http_benchmark(
                url=f"http://127.0.0.1:{info['port']}/hello.txt",
                total_requests=6,
                concurrency=2,
            )
            self.assertEqual(bench["succeeded"], 6)
            self.assertGreater(bench["qps"], 0)
        finally:
            srv.stop()

        # 3. Webhook Capture Server
        wh = WebhookCaptureServer()
        try:
            wh_info = wh.start(host="127.0.0.1", port=0)
            wh.set_mock_response(201, '{"status":"accepted"}')
            resp = httpx.post(f"http://127.0.0.1:{wh_info['port']}/hook?foo=bar", content='{"event":"push"}', timeout=5.0)
            self.assertEqual(resp.status_code, 201)
            recs = wh.get_records()
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["method"], "POST")
            self.assertEqual(recs[0]["query"]["foo"], ["bar"])
            self.assertIn("push", recs[0]["body"])
        finally:
            wh.stop()

        # 5. TOTP / HOTP (RFC 6238 test vector for SHA1 secret GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ at t=59 -> 287082)
        t_res = DevProService.totp_generate("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", digits=8, period=30, algorithm="sha1", timestamp=59)
        self.assertEqual(t_res["code"], "94287082")
        uri = DevProService.build_otpauth_uri("JBSWY3DPEHPK3PXP", account="alice", issuer="MTools")
        parsed_uri = DevProService.parse_otpauth_uri(uri)
        self.assertEqual(parsed_uri["secret"], "JBSWY3DPEHPK3PXP")
        self.assertEqual(parsed_uri["issuer"], "MTools")
        self.assertTrue(len(DevProService.qr_base64(uri)) > 50)

    def test_dev_ops_services_docker_config_id_unicode_log_web(self):
        # Docker
        comp = DevOpsService.docker_run_to_compose(
            "docker run -d --name app -p 8080:80 -v /data:/app/data -e ENV=prod --restart always nginx:alpine"
        )
        self.assertIn("nginx:alpine", comp)
        self.assertIn("8080:80", comp)
        run_back = DevOpsService.compose_to_docker_run(comp)
        self.assertIn("docker run", run_back)
        self.assertIn("nginx:alpine", run_back)

        # Config Gen
        ng = DevOpsService.generate_nginx_config("api.demo.com", "http://127.0.0.1:9000", enable_ssl=True, enable_ws=True)
        self.assertIn("listen 443 ssl", ng)
        self.assertIn("Upgrade $http_upgrade", ng)
        self.assertIn("__pycache__/", DevOpsService.generate_gitignore(["python", "node"]))
        self.assertIn("root = true", DevOpsService.generate_editorconfig())
        self.assertIn("MIT License", DevOpsService.generate_license("MIT", "Tester"))

        # ID Gen & Inspect
        for kind in ("uuid7", "ulid", "snowflake", "objectid"):
            gid = DevOpsService.generate_ids(kind, count=1)[0]
            insp = DevOpsService.inspect_id(gid)
            self.assertIn("datetime_utc", insp)

        # Unicode & invisible chars
        u_info = DevOpsService.inspect_unicode("A\u200bB")
        self.assertEqual(u_info["invisible_count"], 1)
        cleaned = DevOpsService.clean_invisible_chars("Ａ\u200bＢ", normalize_width=True)
        self.assertEqual(cleaned["cleaned"], "AB")
        self.assertEqual(cleaned["removed_count"], 1)

        # Log analyzer
        log_txt = '{"level":"error","msg":"db down"}\n2026-12-04 INFO ok\n2026-12-04 ERROR timeout\n'
        log_res = DevOpsService.analyze_logs(log_txt, level_filter="ERROR")
        self.assertEqual(log_res["levels"]["ERROR"], 2)
        self.assertTrue(log_res["is_jsonl"])
        self.assertEqual(log_res["matched_count"], 2)

        # Web/CSS
        self.assertEqual(DevOpsService.minify_css("/* c */ .a { color: red; }"), ".a{color:red}")
        self.assertEqual(DevOpsService.strip_html_tags("<div><script>x=1</script><p>Hello <b>World</b></p></div>"), "Hello World")
        self.assertIn("backdrop-filter", DevOpsService.generate_css_effect("glassmorphism"))

    def test_image_pro_services(self):
        img_a = self.root / "a.png"
        img_b = self.root / "b.png"
        im = Image.new("RGB", (256, 256), (40, 120, 200))
        draw = ImageDraw.Draw(im)
        draw.rectangle([20, 20, 120, 120], fill=(220, 60, 60))
        draw.rectangle([140, 140, 240, 240], fill=(50, 210, 90))
        im.save(img_a)

        im2 = im.copy()
        ImageDraw.Draw(im2).rectangle([10, 10, 50, 50], fill=(255, 255, 0))
        im2.save(img_b)

        # 1. Diff
        diff_res = ImageProService.compare_images(img_a, img_b, self.root / "diff.png", mode="heatmap")
        self.assertGreater(diff_res["changed_pixels"], 100)
        self.assertTrue((self.root / "diff.png").exists())

        # 2. Palette
        pal = ImageProService.extract_palette(img_a, num_colors=3, poster_output=self.root / "poster.png")
        self.assertEqual(len(pal["colors"]), 3)
        self.assertIn("--palette-1:", pal["css_variables"])
        self.assertTrue((self.root / "poster.png").exists())

        # 3. Filter
        filt_p = ImageProService.apply_filter(img_a, self.root / "vintage.png", preset="vintage", brightness=1.1)
        self.assertTrue(filt_p.exists())

        # 4. Blind Watermark round-trip
        wm_out = self.root / "wm.png"
        emb = ImageProService.embed_blind_watermark(img_a, wm_out, "MTools-WM-42", strength=32.0)
        self.assertGreaterEqual(emb["redundancy"], 1)
        ext = ImageProService.extract_blind_watermark(wm_out)
        self.assertTrue(ext["found"])
        self.assertEqual(ext["text"], "MTools-WM-42")

        # 5. Social crop, Barcode, ASCII
        sc = ImageProService.social_crop(img_a, self.root / "xhs.png", preset="xiaohongshu_3_4", fit_mode="contain")
        self.assertEqual((sc["width"], sc["height"]), (1242, 1660))
        bc_p = ImageProService.generate_barcode("MTOOLS-123", self.root / "bc128.png", symbology="code128")
        self.assertTrue(bc_p.exists())
        bc39 = ImageProService.generate_barcode("ABC-123", self.root / "bc39.png", symbology="code39")
        self.assertTrue(bc39.exists())
        art = ImageProService.image_to_ascii(img_a, width=32)
        self.assertEqual(len(art.splitlines()[0]), 32)

    def test_media_pro_subtitle_and_ffmpeg_args(self):
        srt_a = self.root / "en.srt"
        srt_b = self.root / "zh.srt"
        srt_a.write_text("1\n00:00:01,000 --> 00:00:03,000\n<b>Hello</b>\n\n2\n00:00:04,000 --> 00:00:06,000\nWorld\n", encoding="utf-8")
        srt_b.write_text("1\n00:00:01,100 --> 00:00:03,100\n你好\n\n2\n00:00:04,000 --> 00:00:06,000\n世界\n", encoding="utf-8")

        sh = MediaProService.shift_subtitle(srt_a, self.root / "shifted.srt", offset_seconds=2.0)
        self.assertEqual(sh["count"], 2)
        self.assertIn("00:00:03,000", (self.root / "shifted.srt").read_text(encoding="utf-8"))

        cl = MediaProService.clean_subtitle(srt_a, self.root / "clean.srt")
        self.assertNotIn("<b>", (self.root / "clean.srt").read_text(encoding="utf-8"))
        self.assertEqual(cl["cleaned_count"], 2)

        bi = MediaProService.merge_bilingual_subtitles(srt_a, srt_b, self.root / "bi.srt")
        self.assertEqual(bi["matched"], 2)
        self.assertIn("你好", (self.root / "bi.srt").read_text(encoding="utf-8"))

        # Mock ffmpeg execution for video_transform, bgm_mix, audio_effects, waveform
        ff = Mock(spec=FFmpegService)
        ff.get_ffmpeg_path.return_value = "ffmpeg"
        mpro = MediaProService(ff)
        with patch("services.media_pro_service.subprocess.run") as run_mock:
            run_mock.return_value = SimpleNamespace(returncode=0, stderr="crop=1280:700:0:10", stdout="")
            det = mpro.detect_black_bars(self.root / "v.mp4")
            self.assertEqual(det["crop"], "1280:700:0:10")
            tr = mpro.transform_video(self.root / "v.mp4", self.root / "v_out.mp4", auto_crop=True, rotate=90, flip_h=True)
            self.assertIn("transpose=1", tr["filters"])
            self.assertIn("hflip", tr["filters"])
            mx = mpro.mix_video_bgm(self.root / "v.mp4", self.root / "a.mp3", self.root / "v_bgm.mp4", mode="mix")
            self.assertEqual(mx["mode"], "mix")
            fx = mpro.process_audio_effects(self.root / "a.mp3", self.root / "a_fx.mp3", denoise=True, channel_mode="mono")
            self.assertEqual(fx["channel_mode"], "mono")
            wf = mpro.render_waveform_png(self.root / "a.mp3", self.root / "wave.png")
            self.assertEqual(wf["width"], 1280)

    def test_others_pro_services(self):
        # 1. Archive & GBK zip fix
        f1 = self.root / "doc.txt"
        f1.write_text("hello archive", encoding="utf-8")
        z_gbk = self.root / "gbk.zip"
        with zipfile.ZipFile(z_gbk, "w") as zf:
            # Simulate legacy Windows GBK-encoded entry (no UTF-8 flag bit)
            raw_gbk = "测试文档.txt".encode("gbk").decode("cp437")
            zi = zipfile.ZipInfo(raw_gbk)
            zi.flag_bits &= ~0x800
            zf.writestr(zi, b"content")
        listed = OthersProService.list_archive(z_gbk, source_encoding="gbk")
        self.assertEqual(listed["entries"][0]["name"], "测试文档.txt")
        self.assertEqual(listed["garbled_count"], 1)
        fixed = OthersProService.fix_zip_encoding(z_gbk, self.root / "utf8.zip")
        self.assertEqual(fixed["fixed_entries"], 1)
        ext = OthersProService.extract_archive(self.root / "utf8.zip", self.root / "ext_out")
        self.assertTrue((self.root / "ext_out" / "测试文档.txt").exists())
        self.assertEqual(ext["count"], 1)
        packed = OthersProService.pack_archive([f1], self.root / "packed.tar.gz", fmt="tar.gz")
        self.assertEqual(packed["packed_count"], 1)

        # 2. Dir sync
        d1, d2 = self.root / "dir_a", self.root / "dir_b"
        d1.mkdir()
        d2.mkdir()
        (d1 / "only_a.txt").write_text("aaa", encoding="utf-8")
        (d2 / "only_b.txt").write_text("bbb", encoding="utf-8")
        dry = OthersProService.sync_directories(d1, d2, dry_run=True)
        self.assertEqual(dry["planned_copy"], 1)
        real = OthersProService.sync_directories(d1, d2, dry_run=False, delete_extra=True)
        self.assertEqual(real["copied"], 1)
        self.assertEqual(real["deleted"], 1)
        self.assertTrue((d2 / "only_a.txt").exists())
        self.assertFalse((d2 / "only_b.txt").exists())

        # 3. Disk analyzer
        (d1 / "empty_sub").mkdir()
        du = OthersProService.analyze_disk_usage(d1)
        self.assertEqual(du["total_files"], 1)
        self.assertIn("empty_sub", du["empty_dirs"])

        # 4. File encrypt/decrypt AES-256-GCM
        secret_f = self.root / "secret.txt"
        secret_f.write_text("Top Secret Payload 中文", encoding="utf-8")
        enc_f = self.root / "secret.txt.mtenc"
        dec_f = self.root / "secret_dec.txt"
        OthersProService.encrypt_file(secret_f, enc_f, "MyStrongPass!")
        OthersProService.decrypt_file(enc_f, dec_f, "MyStrongPass!")
        self.assertEqual(dec_f.read_text(encoding="utf-8"), "Top Secret Payload 中文")
        with self.assertRaises(ValueError):
            OthersProService.decrypt_file(enc_f, dec_f, "WrongPass")

        # 5. PII redact
        pii = OthersProService.redact_pii("联系 13812345678 / a@b.com / sk-abcdef12345678901234", mode="placeholder")
        self.assertIn("[PHONE]", pii["redacted"])
        self.assertIn("[EMAIL]", pii["redacted"])
        self.assertIn("[API_KEY]", pii["redacted"])

        # 6. Snippet vault
        vault = SnippetVault(self.root / "snippets.json")
        self.assertGreaterEqual(len(vault.list_snippets()), 4)
        created = vault.upsert_snippet("My SQL", "SELECT 1;", tags=["sql"])
        self.assertEqual(len(vault.list_snippets(query="SELECT 1")), 1)
        self.assertTrue(vault.delete_snippet(created["id"]))

        # 7. Unit & Math calc
        self.assertEqual(OthersProService.convert_unit(32, "css", "px", "rem")["result"], 2.0)
        self.assertEqual(OthersProService.convert_unit(100, "temperature", "C", "F")["result"], 212.0)
        self.assertEqual(OthersProService.eval_math_expression("sqrt(144) + 2^3")["result"], 20.0)
        with self.assertRaises(ValueError):
            OthersProService.eval_math_expression("__import__('os').system('echo x')")

    def test_all_27_views_parity_registry_and_mcp(self):
        ff = FFmpegService(self.config)
        im_svc = ImageService(self.config)

        # Instantiate all 27 views
        for cls in (
            SqliteViewerView, LocalServerView, WebhookInspectorView, HttpBenchView,
            TotpToolView, DockerConvertView, ConfigGenView, IdInspectorView,
            UnicodeInspectorView, LogAnalyzerView, WebCssToolView,
        ):
            v = cls(self.page, self.config)
            v.cleanup()

        for cls in (ImageDiffView, ImagePaletteView, ImageFilterView, BlindWatermarkView, SocialAsciiView):
            v = cls(self.page, self.config, im_svc)
            v.cleanup()

        for cls in (SubtitleToolView, VideoTransformView, VideoBgmMixView, AudioEffectsView):
            v = cls(self.page, self.config, ff)
            v.cleanup()

        for cls in (
            ArchiveToolView, DirSyncView, DiskAnalyzerView, FileEncryptView,
            PiiRedactView, SnippetVaultView, UnitCalcView,
        ):
            v = cls(self.page, self.config)
            v.cleanup()

        # Check 1:1 card vs _drop_tool_map parity across ALL 4 category views
        parent = ft.Container()
        dev_view = DevToolsView(self.page, self.config, EncodingService(), parent)
        self.assertEqual(len(dev_view.content.controls[0].controls), len(dev_view._drop_tool_map))
        for tname in (
            "sqlite_viewer", "local_server", "webhook_inspector", "http_bench", "totp_tool",
            "docker_convert", "config_gen", "id_inspector", "unicode_inspector", "log_analyzer", "web_css_tool",
        ):
            dev_view.open_tool(tname)
            self.assertEqual(dev_view.current_sub_view_type, tname)
            dev_view._back_to_main()

        img_view = ImageView(self.page, self.config, im_svc, parent)
        self.assertEqual(len(img_view.content.controls[0].controls), len(img_view._drop_tool_map))
        for tname in ("diff", "palette", "filter", "blind_watermark", "social_ascii"):
            img_view.open_tool(tname)
            self.assertEqual(img_view.current_sub_view_type, tname)
            img_view._back_to_main()

        media_view = MediaView(self.page, self.config, parent)
        self.assertEqual(len(media_view.content.controls[0].controls), len(media_view._drop_tool_map))
        with patch.object(media_view.ffmpeg_service, "is_ffmpeg_available", return_value=(True, "ok")):
            for vname in ("audio_effects", "subtitle_tool", "video_transform", "video_bgm_mix"):
                media_view._open_view(vname)
                self.assertEqual(media_view.current_sub_view_type, vname)
                media_view._back_to_main()

        others_view = OthersView(self.page, self.config, parent)
        self.assertEqual(len(others_view.content.controls[0].controls), len(others_view._drop_tool_map))
        for tname in ("archive_tool", "dir_sync", "disk_analyzer", "file_encrypt", "pii_redact", "snippet_vault", "unit_calc"):
            others_view.open_tool(tname)
            self.assertEqual(others_view.current_sub_view_type, tname)
            others_view._restore_main_view()

        # Registry & full 124-tool MCP codegen + handler verification
        clear_registry()
        register_all_tools()
        import mcp_server.app  # noqa: F401 - exercises exec() for all 124 atomic tools
        from mcp_server.action_guides import TOOL_GUIDES
        from mcp_server.capabilities import all_tool_count
        from mcp_server.handlers import call_handler
        from mcp_server.runtime import init_runtime
        from mcp_server.tool_ids import TOOL_ID_MAP

        init_runtime(self.config)
        self.assertEqual(all_tool_count(), 157)

        new_27_ids = (
            "dev.sqlite_viewer", "dev.local_server", "dev.webhook_inspector", "dev.http_bench",
            "dev.totp_tool", "dev.docker_convert", "dev.config_gen", "dev.id_inspector",
            "dev.unicode_inspector", "dev.log_analyzer", "dev.web_css_tool",
            "image.diff", "image.palette", "image.filter", "image.blind_watermark", "image.social_ascii",
            "audio.effects", "video.subtitle_tool", "video.transform", "video.bgm_mix",
            "others.archive_tool", "others.dir_sync", "others.disk_analyzer", "others.file_encrypt",
            "others.pii_redact", "others.snippet_vault", "others.unit_calc",
        )
        for tid in TOOL_ID_MAP:
            self.assertIn(tid, TOOL_GUIDES, msg=f"Missing TOOL_GUIDES for {tid}")
        for tid in new_27_ids:
            self.assertIn(tid, TOOL_ID_MAP)
            self.assertIsNotNone(get_tool(tid), msg=f"Missing tool_registry entry for {tid}")

        # Exercise representative MCP handlers across all 4 groups
        self.assertTrue(json.loads(call_handler("mtools_dev", action="totp_tool", totp_op="generate", secret="JBSWY3DPEHPK3PXP"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="docker_convert", text="docker run -d nginx"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="config_gen", config_op="gitignore", stacks="python"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="id_inspector", id_op="generate", id_kind="ulid", count=2))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="unicode_inspector", text="a\u200bb", unicode_op="clean"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="log_analyzer", text="ERROR fail", level_filter="ERROR"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="web_css_tool", text=".a { color: #000; }", web_op="minify_css"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="local_server", server_op="status"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="webhook_inspector", webhook_op="records"))["ok"])

        sample_img = self.root / "mcp_img.png"
        Image.new("RGB", (64, 64), (100, 150, 200)).save(sample_img)
        self.assertTrue(json.loads(call_handler("mtools_image", action="palette", input_path=str(sample_img), num_colors=3))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_image", action="social_ascii", social_op="barcode", text="TEST-1", output_path=str(self.root / "m_bc.png")))["ok"])

        srt_f = self.root / "m.srt"
        srt_f.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
        self.assertTrue(json.loads(call_handler("mtools_video", action="subtitle_tool", input_path=str(srt_f), sub_op="shift", offset_seconds=1.0))["ok"])

        self.assertTrue(json.loads(call_handler("mtools_others", action="pii_redact", text="13812345678", redact_mode="mask"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_others", action="snippet_vault", snippet_op="list"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_others", action="unit_calc", calc_op="math", text="2+2*3"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_others", action="disk_analyzer", input_path=str(self.root), top_n=5))["ok"])
