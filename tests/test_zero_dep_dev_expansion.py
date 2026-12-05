# -*- coding: utf-8 -*-
"""Tests for the +12 zero-dependency developer & utility tools, UI wiring, registry, and MCP."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import flet as ft
import psutil

from services import ConfigService, DevDataService, DevSysService, EncodingService, ProjectStatsService, SvgToolService
from services.dev_extra_service import DevExtraService
from utils.tool_metadata import clear_registry, get_tool
from utils.tool_registry import register_all_tools
from views.dev_tools.chmod_cheatsheet_view import ChmodCheatsheetView
from views.dev_tools.csv_tool_view import CsvToolView
from views.dev_tools.dev_tools_view import DevToolsView
from views.dev_tools.env_tool_view import EnvToolView
from views.dev_tools.json_query_diff_view import JsonQueryDiffView
from views.dev_tools.keygen_view import KeygenView
from views.dev_tools.mock_data_view import MockDataView
from views.dev_tools.port_process_view import PortProcessView
from views.dev_tools.radix_calc_view import RadixCalcView
from views.dev_tools.text_process_view import TextProcessView
from views.dev_tools.url_parser_view import UrlParserView
from views.others.others_view import OthersView
from views.others.project_stats_view import ProjectStatsView
from views.others.svg_tool_view import SvgToolView


class ZeroDepDevExpansionTests(unittest.TestCase):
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

    def test_dev_data_service_json_csv_url(self):
        sample = json.dumps({
            "store": "MTools",
            "items": [
                {"id": 1, "name": "Alpha", "price": 12.5, "tags": ["a", "b"]},
                {"id": 2, "name": "Beta", "price": 8.0, "tags": ["c"]},
            ],
        })
        self.assertEqual(DevDataService.json_path_query(sample, "$.items[*].name"), ["Alpha", "Beta"])
        self.assertEqual(DevDataService.json_path_query(sample, "$..price"), [12.5, 8.0])
        self.assertEqual(
            [x["name"] for x in DevDataService.json_path_query(sample, "$.items[?(@.price>10)]")],
            ["Alpha"],
        )
        self.assertEqual(DevDataService.json_path_query(sample, "$.items[-1].name"), ["Beta"])

        # Semantic diff ignores key ordering
        left = '{"b": 2, "a": 1, "c": {"x": 10}}'
        right = '{"a": 1, "b": 3, "c": {"x": 10, "y": 20}}'
        diff = DevDataService.json_semantic_diff(left, right)
        self.assertFalse(diff["equal"])
        self.assertEqual(diff["changed"][0]["path"], "$.b")
        self.assertEqual(diff["added"][0]["path"], "$.c.y")

        # Flatten & unflatten round-trip
        orig = {"user": {"name": "Alice", "roles": ["admin", "dev"]}, "active": True}
        flat = DevDataService.json_flatten(json.dumps(orig))
        self.assertEqual(flat["user.roles[0]"], "admin")
        reconstructed = DevDataService.json_unflatten(json.dumps(flat))
        self.assertEqual(reconstructed, orig)

        # Schema inference
        schema = DevDataService.json_to_schema('{"email":"a@b.com","id":"550e8400-e29b-41d4-a716-446655440000"}')
        self.assertEqual(schema["properties"]["email"]["format"], "email")
        self.assertEqual(schema["properties"]["id"]["format"], "uuid")

        # CSV conversion with dedup & sort
        csv_in = "id,name\n2,Bob\n1,Alice\n1,Alice\n"
        md_out = DevDataService.csv_convert(csv_in, "csv", "markdown", dedup=True, sort_col="id")
        self.assertIn("| 1 | Alice |", md_out)
        self.assertEqual(md_out.count("Alice"), 1)
        sql_out = DevDataService.csv_convert(md_out, "markdown", "sql", table_name="users")
        self.assertIn("INSERT INTO `users`", sql_out)
        json_out = DevDataService.csv_convert(csv_in, "csv", "json", dedup=True)
        self.assertEqual(len(json.loads(json_out)), 2)

        # URL parse & build round-trip
        parsed = DevDataService.parse_url("https://example.com:8443/v1/api?a=1&b=hello%20world#top")
        self.assertEqual(parsed["hostname"], "example.com")
        self.assertEqual(parsed["port"], 8443)
        self.assertEqual(parsed["params_dict"]["b"], "hello world")
        built = DevDataService.build_url("https", "example.com", "8443", "/v1/api", [("a", "1")], "top")
        self.assertEqual(built, "https://example.com:8443/v1/api?a=1#top")

    def test_dev_data_service_env_text_mock(self):
        env_a = "# comment\nAPP_NAME=MTools\nOPENAI_API_KEY=sk-secret123456\nexport PORT=8000\n"
        env_b = "APP_NAME=MTools\nPORT=9000\nNEW_FLAG=true\n"
        props = DevDataService.env_convert(env_a, "env", "properties")
        self.assertIn("APP_NAME=MTools", props)
        env_diff = DevDataService.env_diff(env_a, env_b)
        self.assertIn("OPENAI_API_KEY", env_diff["missing_in_right"])
        self.assertIn("NEW_FLAG", env_diff["extra_in_right"])
        self.assertEqual(env_diff["changed"][0]["key"], "PORT")

        masked = DevDataService.env_redact(env_a, mode="mask")
        self.assertIn("sk****56", masked)
        tpl = DevDataService.env_redact(env_a, mode="template")
        self.assertIn("OPENAI_API_KEY=", tpl)
        self.assertNotIn("secret", tpl)

        # Text process & case converter
        lines = "  item10  \nitem2\n\nitem2\n"
        cleaned = DevDataService.process_text(lines, ["trim_lines", "remove_empty", "dedup", "sort_natural"])
        self.assertEqual(cleaned.splitlines(), ["item2", "item10"])

        src = "user_first_name\napiToken"
        self.assertEqual(DevDataService.convert_case(src, "camel").splitlines(), ["userFirstName", "apiToken"])
        self.assertEqual(DevDataService.convert_case(src, "pascal").splitlines(), ["UserFirstName", "ApiToken"])
        self.assertEqual(DevDataService.convert_case(src, "snake").splitlines(), ["user_first_name", "api_token"])
        self.assertEqual(DevDataService.convert_case(src, "kebab").splitlines(), ["user-first-name", "api-token"])
        self.assertEqual(DevDataService.convert_case(src, "constant").splitlines(), ["USER_FIRST_NAME", "API_TOKEN"])
        self.assertEqual(DevDataService.convert_case(src, "dot").splitlines(), ["user.first.name", "api.token"])
        stats = DevDataService.text_stats("你好 world 123")
        self.assertEqual(stats["cjk_chars"], 2)
        self.assertGreaterEqual(stats["words"], 3)

        # Mock data deterministic with seed
        m1 = DevDataService.generate_mock_data(DevDataService.MOCK_TEMPLATES["users"], count=3, output_format="json", seed=42)
        m2 = DevDataService.generate_mock_data(DevDataService.MOCK_TEMPLATES["users"], count=3, output_format="json", seed=42)
        self.assertEqual(m1, m2)
        self.assertEqual(len(json.loads(m1)), 3)
        sql_mock = DevDataService.generate_mock_data({"id": "seq", "name": "name_zh"}, count=2, output_format="sql", seed=1)
        self.assertEqual(sql_mock.count("INSERT INTO"), 2)

    def test_dev_sys_service(self):
        # Radix / bitwise / IEEE-754 / bytes
        rad = DevSysService.convert_radix("255", source_base=10)
        self.assertEqual(rad["hex"], "0xFF")
        self.assertEqual(rad["bin"], "0b11111111")
        self.assertEqual(rad["int8"], -1)
        self.assertEqual(DevSysService.parse_integer(rad["base58"], 58), 255)
        self.assertEqual(DevSysService.parse_integer(rad["base62"], 62), 255)
        self.assertEqual(DevSysService.bitwise_op("0xF0", "0x0F", "or", base=16)["dec"], "255")
        f_info = DevSysService.float_to_ieee754(1.0)
        self.assertEqual(f_info["float32"]["hex"], "0x3F800000")
        b_info = DevSysService.convert_byte_size(1, "GiB")
        self.assertEqual(b_info["MiB"], 1024.0)

        # Keygen / inspect / HMAC / self-signed cert
        for algo in ("ed25519", "rsa2048", "ecdsa_p256"):
            kp = DevSysService.generate_keypair(algo)
            inspected = DevSysService.inspect_key(kp["openssh_public"])
            self.assertEqual(inspected["fingerprint_sha256"], kp["fingerprint_sha256"])

        sig = DevSysService.compute_hmac("hello", "secret", "sha256")
        self.assertEqual(len(sig["hex"]), 64)

        cert = DevSysService.generate_self_signed_cert("dev.local", ["dev.local", "127.0.0.1"], days=30)
        parsed_cert = DevExtraService().parse_pem_certificate(cert["cert_pem"])
        self.assertEqual(parsed_cert["common_name"], "dev.local")
        self.assertIn("127.0.0.1", parsed_cert["san"])

        # Chmod & cheatsheet
        c755 = DevSysService.chmod_from_octal("755")
        self.assertEqual(c755["symbolic"], "rwxr-xr-x")
        c1777 = DevSysService.chmod_from_octal("1777")
        self.assertEqual(c1777["symbolic"], "rwxrwxrwt")
        self.assertTrue(len(DevSysService.search_cheatsheet("http", "404")) >= 1)
        self.assertTrue(len(DevSysService.search_cheatsheet("mime", "json")) >= 1)
        self.assertTrue(len(DevSysService.search_cheatsheet("regex", "Email")) >= 1)

        # Ports & system snapshot (simulate AccessDenied fallback too)
        snap = DevSysService.get_system_snapshot()
        self.assertGreater(snap["memory_total_gb"], 0)
        with patch.object(psutil, "net_connections", side_effect=psutil.AccessDenied(pid=0)):
            ports = DevSysService.list_listening_ports(listen_only=False)
            self.assertIsInstance(ports, list)

    def test_project_stats_and_svg_services(self):
        proj = self.root / "sample_repo"
        (proj / "src").mkdir(parents=True)
        (proj / ".git").mkdir()
        (proj / ".git" / "ignored.py").write_text("x = 1\n", encoding="utf-8")
        (proj / "src" / "app.py").write_text("# header comment\n\ndef main():\n    return 1\n", encoding="utf-8")
        (proj / "src" / "util.ts").write_text("// ts comment\nexport const x = 2;\n", encoding="utf-8")

        tree = ProjectStatsService.generate_tree(proj, max_depth=3)
        self.assertIn("app.py", tree["tree"])
        self.assertNotIn("ignored.py", tree["tree"])

        loc = ProjectStatsService.analyze_code(proj)
        self.assertEqual(loc["totals"]["files"], 2)
        self.assertEqual(loc["totals"]["comment_lines"], 2)
        self.assertEqual(loc["totals"]["code_lines"], 3)

        svg = (
            '<?xml version="1.0"?>\n<!-- comment -->\n'
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100.0000 100.0000">\n'
            '  <title>Test</title><g></g>\n'
            '  <circle cx="50.1234" cy="50" r="20.000" fill="#ff00aa" stroke-width="2"/>\n'
            '</svg>'
        )
        opt = SvgToolService.optimize_svg(svg, precision=2)
        self.assertLess(opt["optimized_bytes"], opt["original_bytes"])
        self.assertNotIn("<title>", opt["optimized"])
        self.assertNotIn("ns0:", opt["optimized"])
        self.assertIn("50.12", opt["optimized"])

        insp = SvgToolService.inspect_svg(svg)
        self.assertIn("#FF00AA", insp["colors"])
        snips = SvgToolService.svg_to_web_snippets(svg)
        self.assertTrue(snips["data_uri_base64"].startswith("data:image/svg+xml;base64,"))
        self.assertIn("strokeWidth=", snips["jsx_snippet"])

    def test_views_parity_and_mcp_registration(self):
        # Instantiate all 12 new sub-views
        JsonQueryDiffView(self.page, self.config)
        CsvToolView(self.page, self.config)
        UrlParserView(self.page, self.config)
        RadixCalcView(self.page, self.config)
        KeygenView(self.page, self.config)
        TextProcessView(self.page, self.config)
        EnvToolView(self.page, self.config)
        MockDataView(self.page, self.config)
        ChmodCheatsheetView(self.page, self.config)
        PortProcessView(self.page, self.config)
        ProjectStatsView(self.page, self.config)
        SvgToolView(self.page, self.config)

        parent = ft.Container()
        dev_view = DevToolsView(self.page, self.config, EncodingService(), parent)
        dev_grid = dev_view.content.controls[0]
        self.assertEqual(len(dev_grid.controls), len(dev_view._drop_tool_map))
        new_dev_names = (
            "json_query_diff", "csv_tool", "url_parser", "radix_calc", "keygen",
            "text_process", "env_tool", "mock_data", "chmod_cheatsheet", "port_process",
        )
        for tname in new_dev_names:
            dev_view.open_tool(tname)
            self.assertEqual(dev_view.current_sub_view_type, tname)
            dev_view._back_to_main()

        others_view = OthersView(self.page, self.config, parent)
        others_grid = others_view.content.controls[0]
        self.assertEqual(len(others_grid.controls), len(others_view._drop_tool_map))
        for tname in ("project_stats", "svg_tool"):
            others_view.open_tool(tname)
            self.assertEqual(others_view.current_sub_view_type, tname)
            others_view._restore_main_view()

        # Registry & MCP validation
        clear_registry()
        register_all_tools()
        import mcp_server.app  # noqa: F401
        from mcp_server.action_guides import TOOL_GUIDES
        from mcp_server.capabilities import all_tool_count
        from mcp_server.handlers import call_handler
        from mcp_server.runtime import init_runtime
        from mcp_server.tool_ids import TOOL_ID_MAP

        init_runtime(self.config)
        self.assertEqual(all_tool_count(), 157)
        new_tool_ids = (
            "dev.json_query_diff", "dev.csv_tool", "dev.url_parser", "dev.radix_calc",
            "dev.keygen", "dev.text_process", "dev.env_tool", "dev.mock_data",
            "dev.chmod_cheatsheet", "dev.port_process",
            "others.project_stats", "others.svg_tool",
        )
        for tid in TOOL_ID_MAP:
            self.assertIn(tid, TOOL_GUIDES, msg=f"Missing TOOL_GUIDES entry for {tid}")
        for tid in new_tool_ids:
            self.assertIn(tid, TOOL_ID_MAP)
            self.assertIsNotNone(get_tool(tid), msg=f"Missing tool_registry entry for {tid}")

        # Exercise all 12 new MCP actions via call_handler
        self.assertTrue(json.loads(call_handler("mtools_dev", action="json_query_diff", text='{"a":1}', json_op="query", json_path="$.a"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="csv_tool", text="a,b\n1,2", source_format="csv", target_format="json"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="url_parser", url_op="parse", url="https://example.com?k=1"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="radix_calc", text="255", radix_op="radix", source_base=10))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="keygen", keygen_op="generate", key_algorithm="ed25519"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="text_process", text="foo_bar", text_op="case", case_style="camel"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="env_tool", text="API_KEY=123456", env_op="mask"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="mock_data", mock_template="users", count=2))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="chmod_cheatsheet", chmod_op="octal", octal="755"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_dev", action="port_process", listen_only=True))["ok"])

        (self.root / "p.py").write_text("print(1)\n", encoding="utf-8")
        self.assertTrue(json.loads(call_handler("mtools_others", action="project_stats", input_path=str(self.root), project_op="both"))["ok"])
        self.assertTrue(json.loads(call_handler("mtools_others", action="svg_tool", svg_op="optimize", text='<svg xmlns="http://www.w3.org/2000/svg"><circle r="1"/></svg>'))["ok"])

    def test_wrap_dropzone_fallback_and_packaged_mode(self):
        import os
        import flet_dropzone as ftd
        from utils.file_utils import wrap_dropzone

        card = ft.Text("card")
        with patch("utils.file_utils.is_packaged_app", return_value=False):
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("MTOOLS_ENABLE_DROPZONE", None)
                plain = wrap_dropzone(card, on_dropped=Mock())
                self.assertIs(plain, card)
                expanded = wrap_dropzone(card, on_dropped=Mock(), expand=True)
                self.assertIsInstance(expanded, ft.Container)
                self.assertTrue(expanded.expand)

        with patch.dict(os.environ, {"MTOOLS_ENABLE_DROPZONE": "1"}):
            wrapped = wrap_dropzone(card, on_dropped=Mock(), expand=True)
            self.assertIsInstance(wrapped, ftd.Dropzone)
