# -*- coding: utf-8 -*-
"""Wave 4 新增 21 项零依赖能力（20 个新工具 + 跨工具流转）单元与集成测试。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import cv2
import flet as ft
import httpx
import numpy as np
from PIL import Image

from mcp_server.action_guides import TOOL_GUIDES
from mcp_server.app import mcp  # noqa: F401 — triggers handler registration
from mcp_server.handlers import call_handler
from mcp_server.runtime import init_runtime
from mcp_server.tool_ids import TOOL_ID_MAP
from services.config_service import ConfigService
from services.dev_advanced_service import (
    DevAdvancedService,
    LocalReverseProxyServer,
    OpenApiMockServer,
)
from services.dev_binary_git_service import DevBinaryGitService
from services.image_creative_service import ImageCreativeService
from services.media_creative_service import MediaCreativeService
from services.others_advanced_service import OthersAdvancedService
from services.platform_productivity_service import (
    ClipboardHistoryService,
    FolderWatcherService,
)
from utils.tool_handoff import apply_text_to_view
from utils.tool_metadata import get_all_tools
from utils.tool_registry import register_all_tools


SAMPLE_OPENAPI = """openapi: "3.0.3"
info:
  title: Pet Demo
  version: "1.0.0"
paths:
  /pets/{id}:
    get:
      summary: Get pet by id
      operationId: getPet
      responses:
        "200":
          description: ok
          content:
            application/json:
              schema:
                type: object
                properties:
                  id:
                    type: integer
                    example: 7
                  name:
                    type: string
                    example: Mochi
"""


# ---------------------------------------------------------------------------
# 1. DevAdvancedService & Local Servers
# ---------------------------------------------------------------------------


def test_llm_tokens_rag_and_prompt():
    est = DevAdvancedService.estimate_tokens("Hello 世界! MTools LLM analyzer 2026.")
    assert est["estimated_tokens"] > 5
    assert est["cjk_chars"] == 2
    assert len(est["models"]) >= 5

    long_txt = "\n\n".join(f"Paragraph {i}: " + ("token " * 30) for i in range(6))
    chunks = DevAdvancedService.chunk_text_rag(long_txt, max_tokens=60, overlap_tokens=10, strategy="paragraph")
    assert chunks["chunk_count"] >= 2
    assert all(c["estimated_tokens"] > 0 for c in chunks["chunks"])

    rendered = DevAdvancedService.render_prompt_template(
        "Hi {{name}}, role={{role}}, missing={{extra}}",
        {"name": "Alice", "role": "Engineer"},
    )
    assert "Hi Alice, role=Engineer" in rendered["rendered"]
    assert rendered["missing_variables"] == ["extra"]

    diff = DevAdvancedService.diff_prompts("Line A\nLine B", "Line A\nLine C")
    assert "-Line B" in diff and "+Line C" in diff


def test_openapi_parse_codegen_mock_and_reverse_proxy():
    parsed = DevAdvancedService.parse_openapi_spec(SAMPLE_OPENAPI)
    assert parsed["title"] == "Pet Demo"
    assert len(parsed["endpoints"]) == 1
    assert parsed["endpoints"][0]["response_example"]["name"] == "Mochi"

    ts_code = DevAdvancedService.generate_openapi_client(SAMPLE_OPENAPI, language="typescript")
    py_code = DevAdvancedService.generate_openapi_client(SAMPLE_OPENAPI, language="python")
    assert "async function getPet" in ts_code
    assert "def getpet(" in py_code

    mock_srv = OpenApiMockServer()
    proxy_srv = LocalReverseProxyServer()
    try:
        m_info = mock_srv.start(SAMPLE_OPENAPI, port=0)
        assert mock_srv.is_running and m_info["route_count"] == 1
        r1 = httpx.get(f"{m_info['url']}/pets/42", timeout=5.0)
        assert r1.status_code == 200
        assert r1.json()["name"] == "Mochi"

        p_info = proxy_srv.start(m_info["url"], port=0)
        assert proxy_srv.is_running
        r2 = httpx.get(f"{p_info['proxy_url']}/pets/99", timeout=5.0)
        assert r2.status_code == 200
        assert r2.json()["id"] == 7

        recs = proxy_srv.get_records()
        assert len(recs) == 1
        assert "curl -X GET" in recs[0]["curl"]

        replay = LocalReverseProxyServer.replay_record(recs[0])
        assert replay["status_code"] == 200
        assert '"Mochi"' in replay["body"]
    finally:
        proxy_srv.stop()
        mock_srv.stop()


# ---------------------------------------------------------------------------
# 2. DevBinaryGitService
# ---------------------------------------------------------------------------


def test_hex_magic_and_decode():
    png_header = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    magic = DevBinaryGitService.detect_magic_bytes(png_header, filename="fake.jpg")
    assert "PNG" in magic["detected_type"]
    assert magic["extension_mismatch"] is True

    dump = DevBinaryGitService.hex_dump(png_header, offset=0, length=32)
    assert "89 50 4E 47" in dump and "IHDR" in dump

    hits = DevBinaryGitService.search_hex_pattern(png_header, "49 48 44 52", mode="hex")
    assert hits == [12]
    hits_ascii = DevBinaryGitService.search_hex_pattern(png_header, "IHDR", mode="ascii")
    assert hits_ascii == [12]

    decoded = DevBinaryGitService.decode_at_offset(b"\x01\x00\x00\x00\x00\x00\x00\x00", offset=0)
    assert decoded["uint32_le"] == 1
    assert decoded["uint32_be"] == 16777216


def test_git_patch_mermaid_table_html():
    repo_root = Path(__file__).resolve().parent.parent
    git_res = DevBinaryGitService.analyze_git_repo(repo_root, max_commits=10)
    assert git_res["commit_count"] >= 1
    assert "Changelog" in git_res["changelog_markdown"] or "##" in git_res["changelog_markdown"]

    sample_patch = (
        "diff --git a/foo.py b/foo.py\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,2 +1,3 @@\n"
        " line1\n"
        "-old\n"
        "+new1\n"
        "+new2\n"
    )
    ps = DevBinaryGitService.parse_patch_summary(sample_patch)
    assert ps["file_count"] == 1 and ps["total_added"] == 2 and ps["total_deleted"] == 1

    sql = """
    CREATE TABLE users (id INT PRIMARY KEY, name VARCHAR(64));
    CREATE TABLE orders (id INT PRIMARY KEY, user_id INT REFERENCES users(id));
    """
    er = DevBinaryGitService.ddl_to_mermaid_er(sql)
    assert "erDiagram" in er and "users" in er and "orders" in er

    cls_md = DevBinaryGitService.json_to_mermaid_class('{"id":1,"profile":{"nick":"a"}}', root_name="Account")
    assert "classDiagram" in cls_md and "class Account" in cls_md

    tsv = "Name\tScore\nAlice\t98\nBob\t85"
    md_tbl = DevBinaryGitService.convert_table_text(tsv, output_format="markdown")
    assert "Name" in md_tbl and "| Alice | 98" in md_tbl
    html_tbl = DevBinaryGitService.convert_table_text(tsv, output_format="html")
    assert "<table>" in html_tbl

    md = DevBinaryGitService.html_to_markdown("<h1>Hello</h1><p>Visit <a href='https://a.com'>Site</a> and <b>bold</b>.</p>")
    assert "# Hello" in md and "[Site](https://a.com)" in md and "**bold**" in md


# ---------------------------------------------------------------------------
# 3. ImageCreativeService
# ---------------------------------------------------------------------------


def test_image_creative_suite(tmp_path: Path):
    # Subtitle long stitch & slice
    p1 = tmp_path / "f1.png"
    p2 = tmp_path / "f2.png"
    Image.new("RGB", (200, 150), (20, 40, 80)).save(p1)
    Image.new("RGB", (200, 150), (80, 40, 20)).save(p2)

    stitched = tmp_path / "long.png"
    s_res = ImageCreativeService.stitch_subtitle_long_image([p1, p2], stitched, subtitle_ratio=0.2)
    assert stitched.is_file()
    assert s_res["height"] == 180

    slice_dir = tmp_path / "slices"
    sl_res = ImageCreativeService.slice_long_image(stitched, slice_dir, slice_height=100, fmt="png")
    assert sl_res["slice_count"] == 2

    # Sprite pack & unpack roundtrip
    icon1 = tmp_path / "home.png"
    icon2 = tmp_path / "star.png"
    Image.new("RGBA", (32, 32), (255, 0, 0, 255)).save(icon1)
    Image.new("RGBA", (24, 24), (0, 255, 0, 255)).save(icon2)
    atlas = tmp_path / "atlas.png"
    pack_res = ImageCreativeService.pack_sprite_sheet([icon1, icon2], atlas, padding=6, css_prefix="ic")
    assert atlas.is_file() and pack_res["count"] == 2 and ".ic-home" in pack_res["css"]

    unpack_dir = tmp_path / "unpacked"
    un_res = ImageCreativeService.unpack_sprite_sheet(atlas, unpack_dir)
    assert un_res["sprite_count"] == 2

    # EXIF shift + GPS coordinate conversion
    jpg_p = tmp_path / "photo.jpg"
    im = Image.new("RGB", (80, 60), (100, 120, 140))
    exif = im.getexif()
    exif[36867] = "2026:01:01 10:00:00"
    im.save(jpg_p, exif=exif)
    sh_res = ImageCreativeService.shift_exif_datetime([jpg_p], offset_seconds=3600, output_dir=tmp_path / "exif_out", artist="Tester")
    assert sh_res["count"] == 1
    assert "11:00:00" in sh_res["results"][0]["new_datetime"]

    coord = ImageCreativeService.convert_coordinates(39.9042, 116.4074, from_crs="wgs84", to_crs="gcj02")
    back = ImageCreativeService.convert_coordinates(
        coord["converted"]["lat"], coord["converted"]["lon"], from_crs="gcj02", to_crs="wgs84"
    )
    assert abs(back["converted"]["lat"] - 39.9042) < 1e-4 and abs(back["converted"]["lon"] - 116.4074) < 1e-4

    # WCAG & Wallpaper
    wcag = ImageCreativeService.check_wcag_contrast("#FFFFFF", "#2563EB")
    assert wcag["contrast_ratio"] > 4.5 and wcag["aa_normal"] is True

    for style in ("mesh", "aurora", "lowpoly", "grain"):
        wp = tmp_path / f"wp_{style}.png"
        w_res = ImageCreativeService.generate_wallpaper(wp, style=style, width=320, height=180, seed=7)
        assert wp.is_file() and w_res["width"] == 320


# ---------------------------------------------------------------------------
# 4. MediaCreativeService
# ---------------------------------------------------------------------------


def test_media_creative_cue_and_contact_sheet(tmp_path: Path):
    cue_text = "00:00 Intro\n01:30 Chapter 1\n03:00:05 Outro"
    tracks = MediaCreativeService.parse_cue_or_timestamps(cue_text)
    assert len(tracks) == 3
    assert tracks[1]["start"] == 90.0 and tracks[1]["title"] == "Chapter 1"

    vid = tmp_path / "tiny.mp4"
    writer = cv2.VideoWriter(str(vid), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (160, 120))
    for i in range(20):
        frame = np.full((120, 160, 3), (i * 10 % 255, 80, 140), dtype=np.uint8)
        writer.write(frame)
    writer.release()

    sheet = tmp_path / "sheet.jpg"
    res = MediaCreativeService().generate_contact_sheet(vid, sheet, cols=2, rows=2, tile_width=120)
    assert sheet.is_file() and res["frames_captured"] == 4


# ---------------------------------------------------------------------------
# 5. OthersAdvancedService & Platform Productivity
# ---------------------------------------------------------------------------


def test_fulltext_search_replace_and_docx(tmp_path: Path):
    (tmp_path / "a.py").write_text("alpha = 1\nTODO: fix alpha\n", encoding="utf-8")
    docx_p = tmp_path / "note.docx"
    with zipfile.ZipFile(docx_p, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Hello TODO in Word</w:t></w:r></w:p></w:body></w:document>",
        )

    sr = OthersAdvancedService.search_files_content(tmp_path, "TODO", include_docs=True)
    assert sr["match_count"] == 2
    assert any(m["file"].endswith(".docx") for m in sr["matches"])

    dry = OthersAdvancedService.replace_in_files(tmp_path, "TODO", "DONE", dry_run=True)
    assert dry["total_replacements"] == 1
    assert "TODO" in (tmp_path / "a.py").read_text(encoding="utf-8")

    real = OthersAdvancedService.replace_in_files(tmp_path, "TODO", "DONE", dry_run=False)
    assert real["total_replacements"] == 1
    assert "DONE" in (tmp_path / "a.py").read_text(encoding="utf-8")


def test_data_chart_shamir_hosts_timezone(tmp_path: Path):
    csv_data = "dept,sales\nAI,120\nAI,80\nWeb,150\nOps,60"
    agg = OthersAdvancedService.aggregate_tabular_data(csv_data, group_by="dept", value_col="sales", agg="sum")
    assert agg["items"][0]["label"] == "AI" and agg["items"][0]["value"] == 200.0

    labels = [x["label"] for x in agg["items"]]
    values = [x["value"] for x in agg["items"]]
    for ctype in ("bar", "line", "pie"):
        out = tmp_path / f"chart_{ctype}.png"
        c_res = OthersAdvancedService.render_chart_png(labels, values, out, chart_type=ctype, title="Sales")
        assert out.is_file() and c_res["chart_type"] == ctype

    secret = "seed-phrase: alpha bravo charlie 中文秘密 2026!"
    shares = OthersAdvancedService.shamir_split(secret, total_shares=5, threshold=3)
    assert len(shares) == 5
    recovered = OthersAdvancedService.shamir_combine([shares[0], shares[2], shares[4]])
    assert recovered == secret

    cards = OthersAdvancedService.render_shamir_cards(shares[:2], tmp_path / "cards", title="Vault")
    assert len(cards) == 2 and Path(cards[0]).is_file()

    pw = OthersAdvancedService.audit_passwords("123456\nCorrect-Horse-Battery-Staple!987")
    assert pw[0]["grade"] in ("F", "D")
    assert pw[1]["entropy_bits"] > 80 and pw[1]["grade"] == "A+"

    vh = OthersAdvancedService.validate_hosts("127.0.0.1 localhost\n10.0.0.1 localhost\nbad_ip foo.bar\n")
    assert vh["entry_count"] == 2
    assert vh["duplicate_count"] >= 1
    assert vh["error_count"] == 1

    mp = OthersAdvancedService.world_meeting_planner("Asia/Shanghai", ["UTC", "America/New_York"])
    assert len(mp["slots"]) == 24
    wd = OthersAdvancedService.date_diff_workdays("2026-12-01", "2026-12-07")
    assert wd["calendar_days"] == 6 and wd["workdays"] == 4


def test_platform_clipboard_watcher_and_handoff(tmp_path: Path):
    cfg = MagicMock(spec=ConfigService)
    cfg.get_data_dir.return_value = tmp_path / "data"
    cfg.get_output_dir.return_value = tmp_path / "out"

    clip = ClipboardHistoryService(cfg)
    e1 = clip.add_entry("https://example.com/api?k=1")
    assert e1 is not None
    assert any(a["tool_id"] == "dev.url_parser" for a in e1["actions"])
    clip.toggle_pin(e1["id"])
    clip.add_entry('{"hello":"world"}')
    removed = clip.clear_unpinned()
    assert removed == 1 and len(clip.list_entries()) == 1

    watch_dir = tmp_path / "inbox"
    out_dir = tmp_path / "outbox"
    watch_dir.mkdir()
    watcher = FolderWatcherService(cfg)
    rule = watcher.add_rule("TestRule", str(watch_dir), str(out_dir), "图片发布优化", [".png"])
    assert len(watcher.rules) == 1
    watcher.delete_rule(rule["id"])
    assert len(watcher.rules) == 0

    class DummyView:
        def __init__(self):
            self.input_field = ft.TextField()
            self.ran = False

        def _run(self):
            self.ran = True

    dv = DummyView()
    assert apply_text_to_view(dv, "hello handoff") is True
    assert dv.input_field.value == "hello handoff" and dv.ran is True


# ---------------------------------------------------------------------------
# 6. Registry & MCP Integration for All 144 Tools
# ---------------------------------------------------------------------------


def test_registry_and_mcp_144_tools(tmp_path: Path):
    init_runtime(ConfigService())
    register_all_tools()
    assert len(get_all_tools()) == 157
    assert len(TOOL_ID_MAP) == 157

    wave4_ids = [
        "image.subtitle_long", "image.sprite_sheet", "image.exif_gps", "image.wcag_wallpaper",
        "audio.split_track", "video.contact_sheet", "video.compose_fx",
        "dev.llm_token", "dev.reverse_proxy", "dev.openapi_mock", "dev.http_probe",
        "dev.hex_inspector", "dev.git_changelog", "dev.mermaid_table",
        "others.clipboard_history", "others.folder_watcher", "others.fulltext_search",
        "others.data_chart", "others.shamir_secret", "others.hosts_timezone",
    ]
    for tid in wave4_ids:
        assert tid in TOOL_ID_MAP
        assert tid in TOOL_GUIDES

    r_llm = json.loads(call_handler("mtools_dev", action="llm_token", llm_op="tokens", text="Hello MTools"))
    assert r_llm["ok"] is True and r_llm["estimated_tokens"] > 0

    r_wcag = json.loads(call_handler("mtools_image", action="wcag_wallpaper", wcag_op="wcag", color="#FFFFFF", bg_color="#111827"))
    assert r_wcag["ok"] is True and r_wcag["aaa_normal"] is True

    r_er = json.loads(call_handler("mtools_dev", action="mermaid_table", mermaid_op="sql_er", text="CREATE TABLE t (id INT PRIMARY KEY);"))
    assert r_er["ok"] is True and "erDiagram" in r_er["result"]

    r_chart = json.loads(
        call_handler(
            "mtools_others",
            action="data_chart",
            text="dept,sales\nAI,120\nWeb,95",
            group_by="dept",
            value_col="sales",
            agg_op="sum",
            chart_type="bar",
            output_path=str(tmp_path / "mcp_chart.png"),
        )
    )
    assert r_chart["ok"] is True and (tmp_path / "mcp_chart.png").is_file()

    r_shamir = json.loads(call_handler("mtools_others", action="shamir_secret", shamir_op="split", text="secret-key", total_shares=4, min_shares=2))
    assert r_shamir["ok"] is True and len(r_shamir["shares"]) == 4

    r_tz = json.loads(call_handler("mtools_others", action="hosts_timezone", hosts_op="workdays", start_date="2026-12-01", end_date="2026-12-10"))
    assert r_tz["ok"] is True and r_tz["calendar_days"] == 9


def test_clipboard_background_monitor_and_global_hotkey_popup(tmp_path: Path):
    import time
    from unittest.mock import patch
    from services.global_hotkey_service import GlobalHotkeyService

    cfg = MagicMock(spec=ConfigService)
    cfg.get_data_dir.return_value = tmp_path / "data"
    cfg.get_output_dir.return_value = tmp_path / "out"
    cfg_store = {
        "clipboard_max_items": 50,
        "clipboard_hotkey": {"ctrl": True, "shift": True, "alt": False, "key": "V"},
        "clipboard_hotkey_enabled": True,
        "clipboard_auto_paste": True,
    }
    cfg.get_config_value.side_effect = lambda k, default=None: cfg_store.get(k, default)

    svc = ClipboardHistoryService(cfg)
    notified = []
    svc.add_listener(lambda: notified.append(True))

    tokens = iter([1, 1, 2, 2, 2, 2])
    reads = iter(["initial text", "copied from browser https://mtools.dev"])

    with (
        patch.object(ClipboardHistoryService, "get_system_clipboard_change_token", side_effect=lambda: next(tokens, 2)),
        patch.object(ClipboardHistoryService, "read_system_clipboard", side_effect=lambda: next(reads, "copied from browser https://mtools.dev")),
    ):
        svc.start_monitoring(interval=0.05)
        try:
            deadline = time.time() + 1.5
            while time.time() < deadline and len(svc.list_entries()) < 2:
                time.sleep(0.04)
        finally:
            svc.stop_monitoring()

    entries = svc.list_entries()
    assert len(entries) >= 2
    assert any("mtools.dev" in e["content"] for e in entries)
    assert len(notified) >= 1

    # Test GlobalHotkeyService clipboard popup selection -> copy_and_mark + simulate_paste
    gh = GlobalHotkeyService(cfg, page=None, clipboard_service=svc)
    assert gh.HOTKEY_CLIPBOARD == 1004
    picked_item = entries[0]
    with (
        patch("utils.clipboard_popup.show_clipboard_popup", return_value={"action": "select", "item": picked_item}),
        patch.object(ClipboardHistoryService, "read_system_clipboard", return_value=picked_item["content"]),
        patch.object(ClipboardHistoryService, "write_system_clipboard", return_value=True) as mock_write,
        patch.object(ClipboardHistoryService, "simulate_paste", return_value=True) as mock_paste,
    ):
        gh.trigger_clipboard_popup()
        deadline = time.time() + 2.0
        while time.time() < deadline and not mock_paste.called:
            time.sleep(0.03)
        assert mock_write.called
        assert mock_paste.called

