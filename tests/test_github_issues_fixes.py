# -*- coding: utf-8 -*-
"""Regression tests for GitHub Issues fixes (#4, #6, #13, #18, #19, #24, #26, #31, #34, #38)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import flet as ft
import pytest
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


def test_windows_first_run_video_freeze_prevention(tmp_path: Path):
    import threading
    from fractions import Fraction
    import numpy as np
    from services.ffmpeg_service import FFmpegService
    from services import video_native
    from utils import onnx_helper

    # 1. Windows 禁用进程内 PyAV d3d11va/dxva2 硬件解码，避免与 Flutter D3D11 + DirectML D3D12 争抢驱动锁
    with patch("sys.platform", "win32"):
        fake_av = type("FakeAV", (), {"codec": type("C", (), {"hwaccel": type("H", (), {"hwdevices_available": staticmethod(lambda: ["d3d11va", "dxva2", "cuda"])})})})
        assert video_native._decoder_device(fake_av, "h264_nvenc") is None
        assert video_native._decoder_device(fake_av, "libx264") is None

    # 2. CUDA Provider 即使在大显存配置下也必须使用 HEURISTIC，避免首次推理 EXHAUSTIVE 穷举卡死
    fake_ort = type("FakeOrt", (), {"get_available_providers": staticmethod(lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"])})
    with patch("platform.system", return_value="Windows"), \
         patch("utils.onnx_helper._get_ort", return_value=fake_ort), \
         patch("utils.onnx_helper._validate_cuda_device_id", return_value=0), \
         patch("utils.inference_memory.cuda_memory_limit", return_value=8192):
        provs = onnx_helper.create_provider_options(use_gpu=True, gpu_device_id=0, gpu_memory_limit=8192)
        cuda_entry = next(p for p in provs if isinstance(p, tuple) and p[0] == "CUDAExecutionProvider")
        assert cuda_entry[1]["cudnn_conv_algo_search"] == "HEURISTIC"

    # 3. PyAV try_native_export 必须在单一固定解码线程内完成首帧与后续帧解码，严禁跨线程消费解码上下文
    try:
        import av
        sample_mp4 = tmp_path / "sample.mp4"
        out_mp4 = tmp_path / "out.mp4"
        with av.open(str(sample_mp4), "w") as container:
            st = container.add_stream("mpeg4", rate=10)
            st.width, st.height, st.pix_fmt = 64, 48, "yuv420p"
            for i in range(4):
                arr = np.full((48, 64, 3), i * 40, dtype=np.uint8)
                vf = av.VideoFrame.from_ndarray(arr, format="bgr24")
                for pkt in st.encode(vf):
                    container.mux(pkt)
            for pkt in st.encode():
                container.mux(pkt)

        decode_thread_ids: list[int] = []
        orig_demux = video_native._demux_and_decode_events

        def _tracked_demux(*args, **kwargs):
            for item in orig_demux(*args, **kwargs):
                decode_thread_ids.append(threading.get_ident())
                yield item

        with patch("services.video_native._demux_and_decode_events", side_effect=_tracked_demux):
            cnt = video_native.try_native_export(
                sample_mp4, out_mp4, 0, Fraction(10, 1),
                lambda frames, _fps: (f for f in frames),
                width=64, height=48, rotation=0, sar=Fraction(1, 1),
                codec_options=("mpeg4", {"q:v": "4"}), audio_codec="aac",
                use_gpu=False, total=4, progress=None, max_frames=0,
            )
        assert cnt == 4
        assert len(decode_thread_ids) == 4
        assert len(set(decode_thread_ids)) == 1
        assert decode_thread_ids[0] != threading.get_ident()
    except ImportError:
        pass

    # 4. FFmpegService.safe_probe 缓存命中验证，避免拖动倍率滑块或选文件时在 UI 线程反复拉起 ffprobe
    ff = FFmpegService()
    dummy_vid = tmp_path / "probe_target.mp4"
    dummy_vid.write_bytes(b"0123456789")
    FFmpegService.invalidate_probe_cache()
    with patch.object(ff, "get_ffprobe_path", return_value="ffprobe"), \
         patch("subprocess.run") as mock_run:
        mock_run.return_value = type("R", (), {"returncode": 0, "stdout": b'{"streams":[{"codec_type":"video","width":1280,"height":720}]}'})()
        r1 = ff.safe_probe(str(dummy_vid))
        r2 = ff.safe_probe(str(dummy_vid))
        assert r1 == r2
        assert mock_run.call_count == 1


def test_media_views_cuda_guard_gpu_filter_and_pyav_compat(tmp_path):
    """验证剩余修复：CUDA 显存/内存守卫分块上限、外部权重跳过缓存、虚拟显卡过滤、PyAV 兼容与视图回调。"""
    import asyncio
    from fractions import Fraction
    from types import SimpleNamespace
    import numpy as np
    from services.image_service import BackgroundRemover, ImageEnhancer
    from services import video_native
    from utils.platform_utils import _is_virtual_adapter

    # 1. BackgroundRemover 不应存在误粘贴的 ImageEnhancer.warmup；ImageEnhancer 保留 warmup
    assert not hasattr(BackgroundRemover, "warmup")
    assert hasattr(ImageEnhancer, "warmup")

    # 2. CUDA 下 tile_size=512 时 batch_size 限制为 2（避免 4.15 GiB 内存守卫在 8GB 内存机器直接报 MemoryError）
    enh = ImageEnhancer.__new__(ImageEnhancer)
    enh.sess = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(shape=["batch", 3, "h", "w"])])
    enh.using_gpu = True
    enh.device_info = "CUDAExecutionProvider"
    enh._coreml_enabled = False
    enh.tile_size, enh.tile_overlap = 512, 8
    enh.current_scale = enh.model_scale = 4
    seen_guard_bytes: list[int] = []
    seen_batch_sizes: list[int] = []

    def _fake_check(need_bytes: int) -> None:
        seen_guard_bytes.append(need_bytes)

    def _fake_tiles(frame, previous, previous_tiles, batch_size, cancelled):
        seen_batch_sizes.append(batch_size)
        return np.zeros((frame.shape[0] * 4, frame.shape[1] * 4, 3), dtype=np.uint8), {}

    enh._enhance_video_tiles = _fake_tiles
    frame_1080p = np.zeros((1080, 1920, 3), dtype=np.uint8)
    with patch("utils.inference_memory.InferenceMemoryGuard.check", side_effect=_fake_check):
        out = list(enh.enhance_video_frames([frame_1080p]))
    assert len(out) == 1
    assert seen_batch_sizes == [2]
    assert seen_guard_bytes and seen_guard_bytes[0] < int(1.5 * (1024 ** 3))

    # 3. _get_coreml_session 使用 _enable_model_cache 而不是不存在的 self.config_service
    enh._model_path = tmp_path / "m.onnx"
    enh._cpu_threads = 4
    enh._symbolic_input_shape = ["n", 3, "h", "w"]
    enh._enable_model_cache = False
    enh._coreml_sessions = {}
    with patch("utils.onnx_gpu_fastpath.build_coreml_shaped_session", return_value="fake_coreml") as mock_cm:
        assert enh._get_coreml_session(1, 512, 512) == "fake_coreml"
        assert mock_cm.call_args.kwargs["enable_disk_cache"] is False

    # 4. 虚拟适配器过滤 Microsoft Remote Display Adapter / Oray / ToDesk，保留真实独显与核显
    assert _is_virtual_adapter("Microsoft Remote Display Adapter") is True
    assert _is_virtual_adapter("OrayIddDriver Device") is True
    assert _is_virtual_adapter("Todesk Virtual Display Adapter") is True
    assert _is_virtual_adapter("NVIDIA GeForce RTX 4070") is False
    assert _is_virtual_adapter("AMD Radeon(TM) Graphics") is False

    # 5. PyAV 无硬件解码时不传 hwaccel=None（兼容旧版 PyAV），并在 TypeError 时安全回退 None
    open_calls: list[dict] = []

    class _FakeAv:
        class FFmpegError(Exception):
            pass

        @staticmethod
        def open(path, *args, **kwargs):
            open_calls.append(dict(kwargs))
            raise TypeError("simulated old PyAV mismatch")

    with patch.dict("sys.modules", {"av": _FakeAv}):
        res = video_native.try_native_export(
            tmp_path / "in.mp4", tmp_path / "out.mp4", 0, Fraction(30, 1),
            lambda frames, _fps: frames,
            width=64, height=64, rotation=0, sar=Fraction(1, 1),
            codec_options=("libx264", {}), audio_codec="aac",
            use_gpu=False, total=1, progress=None, max_frames=0,
        )
    assert res is None
    assert open_calls and "hwaccel" not in open_calls[0]

    # 6. VideoInterpolationView 空态回调接收 event 参数、输出目录写入 output_dir_field、设备探测经由 page.run_task
    from views.media.video_interpolation_view import VideoInterpolationView
    v = VideoInterpolationView.__new__(VideoInterpolationView)
    v.is_destroyed = False
    v.output_dir_field = SimpleNamespace(value="")
    v.model_info_text = SimpleNamespace(value="")
    scheduled: list = []
    v._page = SimpleNamespace(update=lambda: None, run_task=lambda fn: scheduled.append(fn))
    v._refresh_device_hint_async()
    assert scheduled == [v._probe_device_hint_task]
    with patch("views.media.video_interpolation_view.get_directory_path", return_value=str(tmp_path)):
        asyncio.run(v._on_browse_output(SimpleNamespace()))
    assert v.output_dir_field.value == str(tmp_path)
    with patch("views.media.video_interpolation_view.pick_files", return_value=[]):
        asyncio.run(v._on_select_files(SimpleNamespace()))


def test_issue_40_windows_dpi_manifest_and_no_late_process_dpi_mutation(tmp_path):
    """回归验证 Issue #40：Windows 打包必须合并保留 PerMonitorV2 + UTF-8 清单，且运行时不得滞后改写进程级 DPI。"""
    import ast
    import re
    import xml.etree.ElementTree as ET

    root = Path(__file__).resolve().parents[1]

    # 1. build.yml 清单合并必须使用 -inputresource 合并，同时包含 PerMonitorV2、true/pm、UTF-8 与重复元素校验
    workflow_text = (root / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    assert "-inputresource:{exe};#1" in workflow_text
    assert "PerMonitorV2" in workflow_text
    assert "true/pm" in workflow_text
    assert "UTF-8" in workflow_text
    assert 'embedded_text.count("<dpiAwareness") != 1' in workflow_text

    # 2. flet_build.py 本地构建补丁同样补齐 runner.exe.manifest 的 UTF-8 与 PerMonitorV2
    import importlib.util
    spec = importlib.util.spec_from_file_location("flet_build_mod", root / "flet_build.py")
    fb_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fb_mod)
    runner_manifest = tmp_path / "windows" / "runner" / "runner.exe.manifest"
    runner_manifest.parent.mkdir(parents=True, exist_ok=True)
    runner_manifest.write_text(
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">\n'
        '  <application xmlns="urn:schemas-microsoft-com:asm.v3">\n'
        '    <windowsSettings>\n'
        '      <dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2</dpiAwareness>\n'
        '    </windowsSettings>\n'
        '  </application>\n'
        '</assembly>\n',
        encoding="utf-8",
    )
    with patch("sys.platform", "win32"):
        assert fb_mod.patch_windows_runner_manifest(tmp_path) is True
    patched_xml = runner_manifest.read_text(encoding="utf-8")
    ET.fromstring(patched_xml)
    assert "PerMonitorV2" in patched_xml and "UTF-8" in patched_xml

    # 3. src/main.py 严禁在窗口创建后的运行时调用进程级 SetProcessDpiAwarenessContext / SetProcessDpiAwareness
    main_tree = ast.parse((root / "src" / "main.py").read_text(encoding="utf-8"))
    called_attrs = {
        node.func.attr
        for node in ast.walk(main_tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "SetProcessDpiAwarenessContext" not in called_attrs
    assert "SetProcessDpiAwareness" not in called_attrs

    # 4. src/utils/screen_selector.py 不得调用进程级 SetProcessDPIAware，改用线程级 SetThreadDpiAwarenessContext
    sel_tree = ast.parse((root / "src" / "utils" / "screen_selector.py").read_text(encoding="utf-8"))
    sel_attrs = {
        node.func.attr
        for node in ast.walk(sel_tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "SetProcessDPIAware" not in sel_attrs
    assert "SetThreadDpiAwarenessContext" in (root / "src" / "utils" / "screen_selector.py").read_text(encoding="utf-8")


def test_windows_ort_preloads_do_not_mix_sherpa_and_app_providers(tmp_path):
    from utils.patch import _windows_ort_preloads

    capi = tmp_path / "onnxruntime" / "capi"
    sherpa = tmp_path / "sherpa_onnx" / "lib"
    for folder in (capi, sherpa):
        folder.mkdir(parents=True)
        (folder / "onnxruntime.dll").touch()
        (folder / "onnxruntime_providers_shared.dll").touch()
    (sherpa / "onnxruntime_providers_cuda.dll").touch()
    (capi / "DirectML.dll").touch()
    assert _windows_ort_preloads([sherpa, capi]) == [
        capi / "DirectML.dll", capi / "onnxruntime_providers_shared.dll", capi / "onnxruntime.dll",
    ]
    (capi / "DirectML.dll").unlink()
    (capi / "onnxruntime_providers_cuda.dll").touch()
    assert _windows_ort_preloads([capi, sherpa]) == [
        capi / "onnxruntime_providers_shared.dll", capi / "onnxruntime_providers_cuda.dll", capi / "onnxruntime.dll",
    ]


def test_windows_startup_with_custom_font_when_page_fonts_is_none(tmp_path):
    """回归验证：Flet 1.0 中 page.fonts 默认为 None，Windows/桌面端配置了 custom_font_file 时启动不得抛 TypeError。"""
    import ast
    from types import SimpleNamespace
    import flet as ft
    import main as app_main

    # 1. 静态守护：全仓库禁止对 *.fonts[...] 直接做下标写入（必须经 dict 拷贝后整体赋值 page.fonts = ...）
    root = Path(__file__).resolve().parents[1]
    for py_file in (root / "src").rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.value, ast.Attribute)
                        and target.value.attr == "fonts"
                    ):
                        raise AssertionError(f"禁止直接下标写入 *.fonts[...]: {py_file}:{node.lineno}")

    # 2. 真实执行 main(page)：模拟 Windows 平台 + Flet 1.0 默认 page.fonts = None + 已配置存在的自定义字体
    from services import ConfigService, NotepadService, ReminderService

    dummy_font = tmp_path / "HarmonyOS_Sans_SC.ttf"
    dummy_font.write_bytes(b"\x00\x01\x00\x00dummy-ttf")
    with patch.object(ConfigService, "_get_config_dir", return_value=tmp_path):
        real_cfg = ConfigService()
    real_cfg.set_config_value("data_dir", str(tmp_path / "data"))
    real_cfg.set_config_value("custom_font_file", str(dummy_font))
    real_cfg.set_config_value("font_family", "CustomFont_HarmonyOS_Sans_SC")
    real_cfg.set_config_value("auto_check_update", False)
    real_cfg.set_config_value("show_weather", False)
    real_cfg.set_config_value("minimize_to_tray", False)

    def _make_flet1_page():
        added = []
        tasks = []
        return SimpleNamespace(
            fonts=None,  # Flet 1.0 Page.fonts 默认就是 None！
            title="",
            window=SimpleNamespace(
                title_bar_hidden=False,
                title_bar_buttons_hidden=False,
                opacity=1.0,
                maximized=False,
                on_event=None,
            ),
            theme_animation_style=None,
            theme=None,
            dark_theme=None,
            theme_mode=ft.ThemeMode.SYSTEM,
            platform_brightness=ft.Brightness.DARK,
            padding=None,
            spacing=None,
            overlay=[],
            services=[],
            route="/",
            web=False,
            on_route_change=None,
            on_keyboard_event=None,
            add=lambda *ctrls: added.extend(ctrls),
            update=lambda *ctrls: None,
            run_task=lambda fn, *a, **kw: tasks.append((fn, a, kw)),
            show_dialog=lambda dlg: None,
            pop_dialog=lambda: None,
            _added=added,
            _tasks=tasks,
        )

    prev_notepad_inst = getattr(NotepadService, "_instance", None)
    prev_reminder_inst = getattr(ReminderService, "_instance", None)
    try:
        page = _make_flet1_page()
        with (
            patch("sys.platform", "win32"),
            patch("main.ConfigService", return_value=real_cfg),
            patch("faulthandler.enable"),
            patch("services.local_ai_api_server.run_local_ai_startup_hooks"),
        ):
            app_main.main(page)

        assert page.fonts == {"CustomFont_HarmonyOS_Sans_SC": str(dummy_font)}
        assert page.window.title_bar_buttons_hidden is True
        assert page.theme.font_family == "CustomFont_HarmonyOS_Sans_SC"
        assert len(page._added) == 1

        # 3. 当配置的自定义字体文件已被用户删除时，启动应自动清理失效路径并回退系统默认字体
        dummy_font.unlink()
        page2 = _make_flet1_page()
        with (
            patch("sys.platform", "win32"),
            patch("main.ConfigService", return_value=real_cfg),
            patch("faulthandler.enable"),
            patch("services.local_ai_api_server.run_local_ai_startup_hooks"),
        ):
            app_main.main(page2)

        assert page2.fonts is None
        assert real_cfg.get_config_value("custom_font_file") is None
        assert real_cfg.get_config_value("font_family") == "System"
    finally:
        NotepadService._instance = prev_notepad_inst
        ReminderService._instance = prev_reminder_inst


def test_issue41_image_enhancer_adaptive_tiling_and_oom_self_healing(tmp_path):
    """验证 Issue #41 修复：重型/轻量超分模型按显存智能分块、DirectML 0x8007000E 与二次包装异常识别、<=512px 防反向扩容、阶梯缩块自愈与 CPU 终极回退。"""
    from types import SimpleNamespace
    import numpy as np
    from PIL import Image
    from services.image_service import ImageEnhancer
    from utils.onnx_helper import parse_onnx_error

    # 1. DirectML D3D12 E_OUTOFMEMORY (0x8007000E) 与二次包装的中文「GPU 显存不足」均须识别为 gpu_memory
    dml_oom = RuntimeError(
        "[ONNXRuntimeError] : 1 : FAIL : DmlExecutionProvider D3D12 CreateCommittedResource failed 0x8007000E (Not enough memory resources are available)"
    )
    assert parse_onnx_error(dml_oom)["type"] == "gpu_memory"
    wrapped_oom = RuntimeError("GPU 显存不足: 建议：降低显存限制")
    assert parse_onnx_error(wrapped_oom)["type"] == "gpu_memory"

    # 2. 重型 RRDB 模型 (RealESRGAN_x4plus >= 12MB) 与轻量 V3 模型 (3~5MB) 按显存预算分档初始 tile_size 与 batch_size
    enh_cfg = ImageEnhancer.__new__(ImageEnhancer)
    enh_cfg.using_gpu = True
    enh_cfg._coreml_enabled = False
    enh_cfg.sess = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(shape=["b", 3, "h", "w"])])

    # 重型模型在不同 CUDA gpu_mem_limit 下的初始分块
    enh_cfg._is_heavy_model = True
    enh_cfg.device_info = "CUDAExecutionProvider"
    assert enh_cfg._choose_initial_tile_size(
        input_shape=["b", 3, "h", "w"],
        prov_name="CUDAExecutionProvider",
        providers=[("CUDAExecutionProvider", {"gpu_mem_limit": 1100 * 1024 * 1024})],
        gpu_device_id=0,
        gpu_memory_limit=8192,
    ) == 128
    assert enh_cfg._choose_initial_tile_size(
        input_shape=["b", 3, "h", "w"],
        prov_name="CUDAExecutionProvider",
        providers=[("CUDAExecutionProvider", {"gpu_mem_limit": 2000 * 1024 * 1024})],
        gpu_device_id=0,
        gpu_memory_limit=8192,
    ) == 192
    assert enh_cfg._choose_initial_tile_size(
        input_shape=["b", 3, "h", "w"],
        prov_name="CUDAExecutionProvider",
        providers=[("CUDAExecutionProvider", {"gpu_mem_limit": 4096 * 1024 * 1024})],
        gpu_device_id=0,
        gpu_memory_limit=8192,
    ) == 256
    enh_cfg.tile_size = 256
    assert enh_cfg._recommended_tile_batch_size() == 1

    # DirectML 下重型模型上限不超过 256
    with patch("services._gguf.hardware._probe_discrete_gpus", return_value=[{"vram_gb": 16.0, "free_gb": 14.0}]):
        assert enh_cfg._choose_initial_tile_size(
            input_shape=["b", 3, "h", "w"],
            prov_name="DmlExecutionProvider",
            providers=["DmlExecutionProvider"],
            gpu_device_id=0,
            gpu_memory_limit=8192,
        ) == 256

    # 轻量 V3 模型在 4GB+ CUDA 下仍保持 512 + batch_size=2 高吞吐
    enh_cfg._is_heavy_model = False
    assert enh_cfg._choose_initial_tile_size(
        input_shape=["b", 3, "h", "w"],
        prov_name="CUDAExecutionProvider",
        providers=[("CUDAExecutionProvider", {"gpu_mem_limit": 4096 * 1024 * 1024})],
        gpu_device_id=0,
        gpu_memory_limit=8192,
    ) == 512

    # 3. 验证 <=512px (480x480 RGBA) 图片在运行时遭遇显存不足时不会反向 Pad 成 512x512 崩溃，而是阶梯缩块至 128x128 无损完成
    enh = ImageEnhancer.__new__(ImageEnhancer)
    enh._video_cancel_lock = __import__("threading").Lock()
    enh._video_cancel_event = None
    enh._active_run_options = None
    enh.input_name = "input"
    enh.output_name = "output"
    enh.using_gpu = True
    enh._coreml_enabled = False
    enh._is_heavy_model = True
    enh._dynamic_spatial = True
    enh.device_info = "DmlExecutionProvider"
    enh.tile_size = 512
    enh.tile_overlap = 8
    enh.model_scale = 4
    enh.current_scale = 4.0

    attempted_shapes: list[tuple[int, int, int]] = []

    def _gpu_run_max_128(_, feeds, **__):
        x = feeds["input"]
        b, c, h, w = x.shape
        attempted_shapes.append((b, h, w))
        if h > 128 or w > 128 or b > 1:
            raise RuntimeError("DmlExecutionProvider 0x8007000E Not enough memory resources are available")
        return [np.repeat(np.repeat(x, 4, axis=2), 4, axis=3)]

    enh.sess = SimpleNamespace(
        get_inputs=lambda: [SimpleNamespace(name="input", shape=["b", 3, "h", "w"])],
        run=_gpu_run_max_128,
    )

    src_rgba = Image.new("RGBA", (480, 480), (40, 120, 210, 180))
    out_img = enh.enhance_image(src_rgba)
    assert out_img.mode == "RGBA"
    assert out_img.size == (1920, 1920)
    assert enh.tile_size == 128
    assert enh.using_gpu is True

    # 同批次下一张图直接复用已收敛的 tile_size=128，零重复 OOM
    attempted_shapes.clear()
    out_img2 = enh.enhance_image(Image.new("RGB", (300, 200), (80, 90, 100)))
    assert out_img2.size == (1200, 800)
    assert all(h <= 128 and w <= 128 for _, h, w in attempted_shapes)

    # 4. 极端场景：连最小 64x64 GPU 分块都显存耗尽时，自动释放显存并回退 CPU 会话保底完成（含视频流帧增强）
    def _always_gpu_oom(_, feeds, **__):
        raise RuntimeError("BFCArena::AllocateRawInternal available memory of 0 is smaller than requested bytes")

    def _build_cpu_sess():
        return SimpleNamespace(
            get_inputs=lambda: [SimpleNamespace(name="input", shape=["b", 3, "h", "w"])],
            run=lambda _, feeds, **__: [np.repeat(np.repeat(feeds["input"], 4, axis=2), 4, axis=3)],
        )

    enh.sess = SimpleNamespace(
        get_inputs=lambda: [SimpleNamespace(name="input", shape=["b", 3, "h", "w"])],
        run=_always_gpu_oom,
    )
    enh._cpu_session_factory = _build_cpu_sess
    vid_frames = [np.full((160, 240, 3), 64, dtype=np.uint8)]
    vid_out = list(enh.enhance_video_frames(vid_frames))
    assert len(vid_out) == 1 and vid_out[0].shape == (640, 960, 3)
    assert enh.using_gpu is False
    assert enh.device_info == "CPUExecutionProvider"


def test_cross_tool_onnx_and_sherpa_oom_cpu_fallbacks(tmp_path):
    """验证全站其余 ONNX / sherpa-onnx GPU 工具（create_onnx_session、人脸检测超大图缩放、STTN 去水印、MDX 人声分离、OCR、语音识别与 TTS）的显存自愈回退。"""
    from types import SimpleNamespace
    import numpy as np
    import onnxruntime as ort
    from services.face_detection_service import FaceDetector, PriorBox, RETINAFACE_CONFIG
    from services.ocr_service import OCRService
    from services.speech_recognition_service import SpeechRecognitionService
    from services.subtitle_remove_service import SubtitleRemoveService
    from services.tts_service import TTSService
    from services.vocal_separation_service import VocalSeparationService
    from utils.onnx_helper import create_onnx_session

    dummy_onnx = tmp_path / "dummy.onnx"
    dummy_onnx.write_bytes(b"ONNX")

    # 1. create_onnx_session: GPU 会话创建期显存不足自动降级为 CPUExecutionProvider
    seen_provs: list = []

    def _fake_ort_init(path, sess_options=None, providers=None):
        seen_provs.append(list(providers))
        first = providers[0][0] if isinstance(providers[0], tuple) else providers[0]
        if first != "CPUExecutionProvider":
            raise RuntimeError("CUDA out of memory while allocating weights")
        return SimpleNamespace(get_providers=lambda: ["CPUExecutionProvider"])

    with (
        patch("utils.onnx_helper.create_onnx_session_config", return_value=(ort.SessionOptions(), ["DmlExecutionProvider", "CPUExecutionProvider"])),
        patch.object(ort, "InferenceSession", side_effect=_fake_ort_init),
    ):
        sess = create_onnx_session(dummy_onnx)
    assert sess.get_providers() == ["CPUExecutionProvider"]
    assert len(seen_provs) == 2 and seen_provs[1] == ["CPUExecutionProvider"]

    # 2. FaceDetector: 4800x3600 超大图自动等比预缩放至 1920x1440 推理，解码坐标精准还原至 4800x3600，且运行期 GPU OOM 自动切 CPU
    det = FaceDetector.__new__(FaceDetector)
    det.model_path = dummy_onnx
    det._config_service = None
    det.confidence_threshold = 0.5
    det.nms_threshold = 0.2
    det.top_k = 100
    det.keep_top_k = 10
    det.max_detect_side = 1920
    det.using_gpu = True

    seen_det_hw: list[tuple[int, int]] = []

    def _make_retina_outputs(h_in: int, w_in: int):
        n_anchors = PriorBox(RETINAFACE_CONFIG, image_size=(h_in, w_in)).forward().shape[0]
        loc = np.zeros((1, n_anchors, 4), dtype=np.float32)
        conf = np.zeros((1, n_anchors, 2), dtype=np.float32)
        conf[0, -1, 1] = 0.99
        landms = np.zeros((1, n_anchors, 10), dtype=np.float32)
        return [loc, conf, landms]

    det.sess = SimpleNamespace(
        run=lambda _, inp: (_ for _ in ()).throw(RuntimeError("0x8007000E E_OUTOFMEMORY")),
        get_providers=lambda: ["DmlExecutionProvider"],
    )

    def _cpu_det_sess(model_path, config_service=None, use_gpu=None, **kw):
        assert use_gpu is False
        return SimpleNamespace(
            get_providers=lambda: ["CPUExecutionProvider"],
            run=lambda _, inp: (
                seen_det_hw.append((inp["input"].shape[2], inp["input"].shape[3]))
                or _make_retina_outputs(inp["input"].shape[2], inp["input"].shape[3])
            ),
        )

    big_portrait = np.zeros((3600, 4800, 3), dtype=np.uint8)
    with patch("services.face_detection_service.create_onnx_session", side_effect=_cpu_det_sess):
        faces = det.detect(big_portrait)
    assert seen_det_hw == [(1440, 1920)]
    assert det.using_gpu is False
    assert len(faces) == 1
    fx, fy, fw, fh = faces[0].rectangle
    # 最后一个先验框（右下角）必须精准映射回 4800x3600 原图右下角，而非缩略图 1920x1440 坐标
    assert fx + fw / 2 > 4500 and fy + fh / 2 > 3300

    # 3. SubtitleRemoveService (STTN 去水印/去字幕): 运行期 GPU OOM 自动重载 3 个 CPU 会话完成修复
    sttn = SubtitleRemoveService()
    sttn.using_gpu = True
    sttn.encoder_session = SimpleNamespace(run=lambda *_: (_ for _ in ()).throw(RuntimeError("BFCArena::AllocateRawInternal out of memory")))
    sttn.infer_session = SimpleNamespace(run=lambda *_: None)
    sttn.decoder_session = SimpleNamespace(run=lambda *_: None)
    sttn._cpu_sessions_factory = lambda: (
        SimpleNamespace(run=lambda _, d: [d["frames"]]),
        SimpleNamespace(run=lambda _, d: [d["features"][0]]),
        SimpleNamespace(run=lambda _, d: [d["pred_features"]]),
    )
    frames_in = [np.full((8, 8, 3), 120, dtype=np.uint8) for _ in range(4)]
    frames_out = sttn.inpaint(frames_in, fast=True)
    assert len(frames_out) == 4 and sttn.using_gpu is False

    # 4. VocalSeparationService (MDX-Net): 音频块推理 GPU OOM 自动切 CPU 续跑
    vs = VocalSeparationService.__new__(VocalSeparationService)
    vs.config_service = None
    vs._model_path = dummy_onnx
    vs.using_gpu = True
    vs.n_fft = 64
    vs.hop_length = 16
    vs.model_freq_bins = 32
    vs.model_time_frames = 8
    vs.model_channels = 2
    vs.overlap = 0.25
    vs.compensate = 1.0
    vs.invert_output = False
    vs.session = SimpleNamespace(
        get_inputs=lambda: [SimpleNamespace(name="in")],
        get_outputs=lambda: [SimpleNamespace(name="out")],
        run=lambda *_: (_ for _ in ()).throw(RuntimeError("CUDA out of memory")),
    )
    cpu_mdx_sess = SimpleNamespace(
        get_inputs=lambda: [SimpleNamespace(name="in")],
        get_outputs=lambda: [SimpleNamespace(name="out")],
        run=lambda _, d: [np.ones_like(d["in"]) * 0.5],
    )
    with patch("services.vocal_separation_service.create_onnx_session", return_value=cpu_mdx_sess) as mock_vs_cpu:
        v_audio, i_audio = vs._process_audio(np.zeros((2, 256), dtype=np.float32))
    assert vs.using_gpu is False
    assert mock_vs_cpu.call_args.kwargs.get("use_gpu") is False
    assert v_audio.shape == (2, 256)

    # 5. OCRService: 检测阶段 GPU OOM 自动将 det/cls/rec 全部切换至 CPU 完成检测
    ocr = OCRService.__new__(OCRService)
    ocr.config_service = None
    ocr.use_angle_cls = False
    det_f = tmp_path / "det.onnx"
    rec_f = tmp_path / "rec.onnx"
    det_f.write_bytes(b"DET")
    rec_f.write_bytes(b"REC")
    ocr._loaded_model_paths = (det_f, None, rec_f)
    ocr.det_session = SimpleNamespace(
        get_providers=lambda: ["CUDAExecutionProvider"],
        get_inputs=lambda: [SimpleNamespace(name="x")],
        run=lambda *_: (_ for _ in ()).throw(RuntimeError("failed to allocate memory")),
    )
    ocr.cls_session = None
    ocr.rec_session = SimpleNamespace(get_providers=lambda: ["CUDAExecutionProvider"])
    cpu_ocr_sess = SimpleNamespace(
        get_providers=lambda: ["CPUExecutionProvider"],
        get_inputs=lambda: [SimpleNamespace(name="x")],
        run=lambda _, d: [np.zeros((1, 1, d["x"].shape[2], d["x"].shape[3]), dtype=np.float32)],
    )
    with patch("services.ocr_service.create_onnx_session", return_value=cpu_ocr_sess):
        boxes = ocr.detect_text(np.zeros((64, 64, 3), dtype=np.uint8))
    assert boxes == []
    assert ocr.det_session.get_providers() == ["CPUExecutionProvider"]

    # 6. SpeechRecognitionService & TTSService: sherpa-onnx CUDA 运行期 OOM 自动重载 CPU
    sr = SpeechRecognitionService.__new__(SpeechRecognitionService)
    sr.sample_rate = 16000
    sr.current_provider = "cuda"
    sr.recognizer = SimpleNamespace(
        create_stream=lambda: SimpleNamespace(accept_waveform=lambda *_: None, result=SimpleNamespace(text="bad")),
        decode_stream=lambda *_: (_ for _ in ()).throw(RuntimeError("CUDA out of memory")),
    )
    sr._cpu_reload_fn = lambda: SimpleNamespace(
        create_stream=lambda: SimpleNamespace(accept_waveform=lambda *_: None, result=SimpleNamespace(text=" cpu ok ")),
        decode_stream=lambda *_: None,
    )
    assert sr._recognize_audio_chunk(np.zeros(1600, dtype=np.float32)) == "cpu ok"
    assert sr.current_provider == "cpu"

    tts = TTSService.__new__(TTSService)
    tts.current_model_type = "vits"
    tts.current_provider = "cuda"
    tts.sample_rate = 22050
    tts.tts = SimpleNamespace(generate=lambda **_: (_ for _ in ()).throw(RuntimeError("CUDA out of memory")))
    tts._tts_cpu_reload_fn = lambda: SimpleNamespace(
        generate=lambda **_: SimpleNamespace(samples=[0.1, -0.1, 0.05], sample_rate=22050)
    )
    samples, out_sr = tts.generate("你好世界")
    assert out_sr == 22050 and len(samples) == 3 and tts.current_provider == "cpu"



def test_create_onnx_session_accepts_every_kwarg_used_by_callers_and_use_gpu_false_forces_cpu(tmp_path: Path) -> None:
    """回归：v0.2.17 在多个服务中以 use_gpu= 调用 create_onnx_session，但函数签名缺失该参数，
    导致去水印 / OCR 等工具加载模型即抛出 TypeError。此处静态校验全部调用点的关键字参数均存在于真实签名，并验证 use_gpu=False 强制 CPU。"""
    import ast
    import inspect
    from types import SimpleNamespace

    from utils import onnx_helper

    sigs = {
        "create_onnx_session": inspect.signature(onnx_helper.create_onnx_session),
        "create_onnx_session_config": inspect.signature(onnx_helper.create_onnx_session_config),
    }
    src_root = Path(__file__).resolve().parent.parent / "src"
    bad: list[str] = []
    for py in src_root.rglob("*.py"):
        if "__pycache__" in py.parts:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if name not in sigs:
                continue
            for kw in node.keywords:
                if kw.arg is not None and kw.arg not in sigs[name].parameters:
                    bad.append(f"{py.relative_to(src_root)}:{node.lineno} {name}({kw.arg}=...)")
    assert bad == []

    model = tmp_path / "m.onnx"
    model.write_bytes(b"x")
    seen: dict[str, object] = {}

    class _FakeOrt:
        @staticmethod
        def get_available_providers():
            return ["CUDAExecutionProvider", "CPUExecutionProvider"]

        class SessionOptions:
            pass

        class InferenceSession:
            def __init__(self, path, sess_options=None, providers=None):
                seen["providers"] = providers

    cfg = SimpleNamespace(get_config_value=lambda k, d=None: True if k == "gpu_acceleration" else d)
    with patch.object(onnx_helper, "_get_ort", return_value=_FakeOrt), \
         patch.object(onnx_helper, "create_session_options", return_value=object()):
        onnx_helper.create_onnx_session(model, cfg, use_gpu=False)
    assert seen["providers"] == ["CPUExecutionProvider"]


def test_move_dir_resilient_falls_back_to_copy_when_windows_rename_denied(tmp_path: Path) -> None:
    """回归：Windows 上刚解压的扩展目录被杀毒/索引占用时 rename 抛 [WinError 5]，应退避重试并回退复制。"""
    from services import extension_store as es

    src = tmp_path / "stage" / "llama_cpp"
    (src / "bin").mkdir(parents=True)
    (src / "bin" / "llama-server.exe").write_bytes(b"EXE")
    dst = tmp_path / "tools" / "llama_cpp"
    dst.parent.mkdir()

    real_replace = Path.replace
    calls = {"n": 0}

    def _deny(self, target):
        if self == src:
            calls["n"] += 1
            raise PermissionError(5, "拒绝访问")
        return real_replace(self, target)

    with patch.object(Path, "replace", _deny), patch.object(es.time, "sleep", lambda *_: None):
        es._move_dir_resilient(src, dst, attempts=3)
    assert calls["n"] == 3
    assert (dst / "bin" / "llama-server.exe").read_bytes() == b"EXE"
    assert not src.exists()

    # 暂时性占用：第 2 次重试成功
    src2 = tmp_path / "stage2" / "sd_cpp"
    src2.mkdir(parents=True)
    (src2 / "a.txt").write_text("1")
    dst2 = tmp_path / "tools" / "sd_cpp"
    n2 = {"n": 0}

    def _flaky(self, target):
        if self == src2:
            n2["n"] += 1
            if n2["n"] < 2:
                raise PermissionError(5, "拒绝访问")
        return real_replace(self, target)

    with patch.object(Path, "replace", _flaky), patch.object(es.time, "sleep", lambda *_: None):
        es._move_dir_resilient(src2, dst2)
    assert (dst2 / "a.txt").read_text() == "1" and n2["n"] == 2


@pytest.mark.skipif(sys.platform == "win32", reason="使用 shell 脚本模拟 cjpeg 参数行为")
def test_extension_version_probe_uses_single_dash_for_cjpeg(tmp_path: Path) -> None:
    """回归：cjpeg 只认 -version，传 --version 会被当成未知参数、打印用法并以退出码 1 结束，
    导致 MozJPEG 下载完成后提示「无法运行 cjpeg.exe（退出码 1）」。"""
    from services.extension_store import ExtensionStore

    fake = tmp_path / "cjpeg"
    fake.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"-version\" ]; then echo 'mozjpeg version 4.0.3 (build 1)' >&2; exit 0; fi\n"
        "echo 'usage: cjpeg [switches] [inputfile]' >&2; exit 1\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    assert ExtensionStore._version(str(fake), "mozjpeg").startswith("mozjpeg version 4.0.3")
    with pytest.raises(RuntimeError):
        ExtensionStore._version(str(fake), "pngquant")
