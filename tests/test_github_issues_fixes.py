# -*- coding: utf-8 -*-
"""Regression tests for GitHub Issues fixes (#4, #6, #13, #18, #19, #24, #26, #31, #34, #38)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import flet as ft
from PIL import Image

from components.app_theme import resolve_effective_font_family
from components.feature_card import FeatureCard
from components.workspace_ui import (
    apply_tool_display_mode_to_tree,
    set_tool_display_mode,
    tool_grid,
    tool_grid_index,
)
from services.ai_subtitle_fix_service import (
    AISubtitleFixService,
    apply_glossary_placeholder_post,
    apply_glossary_placeholder_pre,
    parse_glossary_text,
)
from services.image_creative_service import ImageCreativeService
from utils.onnx_helper import parse_onnx_error
from utils.subtitle_utils import parse_srt, segments_to_lrc
from views.media.ts_merge_view import TSMergeView
from views.media.video_subtitle_view import VideoSubtitleView


def test_issue_24_ts_merge_unc_path_format():
    unc = Path(r"\\192.168.1.20\Videos\clip'01.ts")
    formatted = TSMergeView._format_concat_entry_path(unc)
    assert formatted.startswith("file:\\\\192.168.1.20")
    assert "'\\''" in formatted


def test_issue_13_srt_font_tags_stripped_in_lrc():
    srt_content = (
        "1\n"
        "00:00:01,500 --> 00:00:04,000\n"
        '<font color="#FFFF00" size="18">{\\an8}第一句带样式台词</font>\n\n'
        "2\n"
        "00:00:05,000 --> 00:00:08,000\n"
        "<b>Hello</b> <i>World</i>\n"
    )
    segs = parse_srt(srt_content)
    assert len(segs) == 2
    assert segs[0]["text"] == "第一句带样式台词"
    assert segs[1]["text"] == "Hello World"
    lrc = segments_to_lrc(segs, title="Demo")
    assert "<font" not in lrc
    assert "{\\an8}" not in lrc
    assert "[00:01.50]第一句带样式台词" in lrc
    assert "[00:05.00]Hello World" in lrc


def test_issue_31_and_4_onnx_cuda_shared_lib_and_dml_tcc_diagnosis():
    cuda_err = RuntimeError("OrtSessionOptionsAppendExecutionProvider_Cuda: Failed to load shared library")
    parsed_cuda = parse_onnx_error(cuda_err)
    assert parsed_cuda["type"] == "cuda_not_available"
    assert "CUDA_FULL" in parsed_cuda["suggestion"]

    dml_err = RuntimeError("DmlExecutionProvider: D3D12 device error 0x887A0004")
    parsed_dml = parse_onnx_error(dml_err)
    assert parsed_dml["type"] == "gpu_not_supported"
    assert "TCC" in parsed_dml["suggestion"]


def test_issue_26_write_full_exif_camera_datetime_and_gps_to_clean_image(tmp_path: Path):
    src = tmp_path / "ai_clean.jpg"
    Image.new("RGB", (64, 48), (90, 140, 210)).save(src)
    out_dir = tmp_path / "out"

    res = ImageCreativeService.shift_exif_datetime(
        [src],
        offset_seconds=0,
        output_dir=out_dir,
        artist="StudioUser",
        copyright_text="Copyright 2026",
        make="Apple",
        model="iPhone 16 Pro",
        explicit_datetime="2026-05-01 14:30:00",
        gps_lat=39.908722,
        gps_lon=116.397499,
        gps_crs="wgs84",
    )
    assert res["count"] == 1
    dst = Path(res["results"][0]["file"])
    assert dst.is_file()

    with Image.open(dst) as im:
        exif = im.getexif()
        assert exif.get(271) == "Apple"
        assert exif.get(272) == "iPhone 16 Pro"
        assert exif.get(306) == "2026:05:01 14:30:00"

    gps_info = ImageCreativeService.extract_gps_info(dst)
    assert gps_info["has_gps"] is True
    assert abs(gps_info["wgs84"]["lat"] - 39.908722) < 1e-3
    assert abs(gps_info["wgs84"]["lon"] - 116.397499) < 1e-3


def test_issue_19_translation_glossary_parsing_and_placeholders():
    raw = "# comment\nAlice = 艾丽丝\nNew York -> 纽约\nMTools: 妙具\n"
    glossary = parse_glossary_text(raw)
    assert ("New York", "纽约") in glossary
    assert ("Alice", "艾丽丝") in glossary
    assert ("MTools", "妙具") in glossary

    pre, repls = apply_glossary_placeholder_pre("Alice arrived in New York with MTools.", glossary)
    assert "Alice" not in pre
    assert "New York" not in pre
    post = apply_glossary_placeholder_post(pre.replace("[[MT0]]", "[[ MT0 ]]"), repls)
    assert "艾丽丝" in post
    assert "纽约" in post
    assert "妙具" in post

    svc = AISubtitleFixService("http://127.0.0.1:11434/v1", "sk-test", "qwen")
    svc.set_glossary(raw)
    prompt_block = svc._build_glossary_prompt_block("Hello Alice!")
    assert "Alice -> 艾丽丝" in prompt_block
    assert svc._enforce_glossary_post("Hello Alice!", "你好 Alice！") == "你好 艾丽丝！"


def test_issue_6_tool_grid_and_compact_list_mode_switching():
    try:
        cards = [
            FeatureCard(ft.Icons.IMAGE, "图片压缩", "无损与有损批量压缩", tool_id="image.compress"),
            FeatureCard(ft.Icons.CROP, "图片裁剪", "自由比例裁剪", tool_id="image.crop", is_pinned=True),
        ]
        grid = tool_grid(cards, display_mode="grid")
        assert cards[0].height == 96
        assert tool_grid_index(1200, 1000, 20, 20, mode="grid") == 0

        apply_tool_display_mode_to_tree(grid, "list")
        assert cards[0].height == 48
        assert cards[1].height == 48
        assert grid.run_spacing == 6
        assert tool_grid_index(1200, 1000, 20, 20, mode="list") == 0
        assert tool_grid_index(1200, 1000, 600, 20, mode="list") == 1

        apply_tool_display_mode_to_tree(grid, "grid")
        assert cards[0].height == 96
        assert grid.run_spacing == 12
    finally:
        set_tool_display_mode("grid")


def test_issue_38_windows_system_font_avoids_legacy_bitmap_system_font():
    with patch("sys.platform", "win32"):
        assert resolve_effective_font_family("System") == "Microsoft YaHei UI"
        assert resolve_effective_font_family("") == "Microsoft YaHei UI"
        assert resolve_effective_font_family("LXGW WenKai") == "LXGW WenKai"
    with patch("sys.platform", "darwin"):
        assert resolve_effective_font_family("System") is None
        assert resolve_effective_font_family("PingFang SC") == "PingFang SC"


def test_issue_18_ass_color_to_hex():
    assert VideoSubtitleView._ass_color_to_hex("&H00FFFF") == "#FFFF00"
    assert VideoSubtitleView._ass_color_to_hex("&HFF0000") == "#0000FF"
    assert VideoSubtitleView._ass_color_to_hex("&H0000FF") == "#FF0000"
