# -*- coding: utf-8 -*-
"""AI 换脸（FaceSwapService / FaceSwapView / ModelStore / MCP）单元与端到端测试。"""

from __future__ import annotations

import struct
from pathlib import Path
from unittest.mock import MagicMock

import cv2
import flet as ft
import numpy as np
import pytest
from PIL import Image

from constants import DEFAULT_FACE_SWAP_MODEL_KEY, FACE_SWAP_MODELS
from mcp_server.action_guides import TOOL_GUIDES
from mcp_server.capabilities import CAPABILITIES
from mcp_server.tool_ids import TOOL_ID_MAP
from services import ConfigService, FFmpegService, ImageService
from services.face_swap_service import (
    ARCFACE_DST_112,
    DetectedFace,
    FaceSwapService,
    FaceTrackState,
    INSWAPPER_DST_128,
    SourceFaceProfile,
    _build_anatomical_face_mask_128,
    _compile_ane_fused_inswapper_fp16,
    _make_static_640_scrfd_onnx_bytes,
    _match_skin_tone_lab,
    _upcast_fp16_onnx_to_fp32_bytes,
    extract_inswapper_emap,
    invert_affine_2x3,
    imwrite_unicode,
    umeyama_similarity_2d,
)
from utils.tool_registry import register_all_tools
from views.image.face_swap_view import FaceSwapView


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _pb_field_varint(field_num: int, val: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(val)


def _pb_field_bytes(field_num: int, payload: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload


def _make_tensor_proto(name: str, dims: list[int], arr: np.ndarray, *, fp16: bool = False) -> bytes:
    body = bytearray()
    for d in dims:
        body += _pb_field_varint(1, d)
    if fp16:
        body += _pb_field_varint(2, 10)  # FLOAT16
        raw = arr.astype("<f2").tobytes()
    else:
        body += _pb_field_varint(2, 1)  # FLOAT
        raw = arr.astype("<f4").tobytes()
    body += _pb_field_bytes(8, name.encode("utf-8"))
    body += _pb_field_bytes(9, raw)
    return bytes(body)


def test_umeyama_similarity_2d_exact_recovery() -> None:
    theta = np.radians(23.5)
    scale = 1.72
    rot = np.array(
        [[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]],
        dtype=np.float32,
    )
    trans = np.array([42.0, -17.5], dtype=np.float32)
    src = (ARCFACE_DST_112 - trans) @ np.linalg.inv(scale * rot).T

    mat = umeyama_similarity_2d(src, ARCFACE_DST_112)
    mapped = src @ mat[:, :2].T + mat[:, 2]
    assert np.allclose(mapped, ARCFACE_DST_112, atol=1e-4)

    imat = invert_affine_2x3(mat)
    back = mapped @ imat[:, :2].T + imat[:, 2]
    assert np.allclose(back, src, atol=1e-3)


def test_extract_inswapper_emap_zero_dep_protobuf(tmp_path: Path) -> None:
    rng = np.random.default_rng(42)
    earlier_fc = rng.standard_normal((512, 512)).astype(np.float32)
    true_emap = rng.standard_normal((512, 512)).astype(np.float32)
    conv_w = rng.standard_normal((64, 3, 3, 3)).astype(np.float32)

    graph = (
        _pb_field_bytes(2, b"test_graph")
        + _pb_field_bytes(5, _make_tensor_proto("fc_weight", [512, 512], earlier_fc))
        + _pb_field_bytes(5, _make_tensor_proto("conv1", [64, 3, 3, 3], conv_w))
        + _pb_field_bytes(5, _make_tensor_proto("initializer", [512, 512], true_emap, fp16=True))
    )
    model_bytes = _pb_field_varint(1, 7) + _pb_field_bytes(7, graph)
    onnx_file = tmp_path / "dummy_inswapper_fp16.onnx"
    onnx_file.write_bytes(model_bytes)

    parsed = extract_inswapper_emap(onnx_file)
    assert parsed.shape == (512, 512)
    assert parsed.dtype == np.float32
    assert np.allclose(parsed, true_emap.astype(np.float16).astype(np.float32), atol=1e-3)


def test_anatomical_mask_and_mouth_preservation() -> None:
    mask_plain = _build_anatomical_face_mask_128(keep_mouth=False)[:, :, 0]
    mask_mouth = _build_anatomical_face_mask_128(keep_mouth=True)[:, :, 0]

    # 四周必须清零以彻底消除 128x128 逆仿射方框接缝
    assert float(mask_plain[0, :].max()) == 0.0
    assert float(mask_plain[-1, :].max()) == 0.0
    assert float(mask_plain[:, 0].max()) == 0.0
    assert float(mask_plain[:, -1].max()) == 0.0
    # 鼻梁中心处于全权重覆盖区
    nose_x, nose_y = int(round(INSWAPPER_DST_128[2, 0])), int(round(INSWAPPER_DST_128[2, 1]))
    assert float(mask_plain[nose_y, nose_x]) > 0.92
    assert float(mask_mouth[nose_y, nose_x]) > 0.85

    # 口型保留开启后，双嘴角中心权重显著降低以透出原片真实嘴唇与牙齿
    mouth_pt = 0.5 * (INSWAPPER_DST_128[3] + INSWAPPER_DST_128[4])
    mx, my = int(round(mouth_pt[0])), int(round(mouth_pt[1] + 1))
    assert float(mask_mouth[my, mx]) < 0.20
    assert float(mask_plain[my, mx]) > 0.80


def test_lab_skin_tone_matching_and_ai_metadata(tmp_path: Path) -> None:
    cool_face = np.full((128, 128, 3), (185, 150, 125), dtype=np.uint8)
    warm_target = np.full((128, 128, 3), (110, 165, 225), dtype=np.uint8)
    mask = _build_anatomical_face_mask_128(keep_mouth=False)[:, :, 0]
    adjusted = _match_skin_tone_lab(cool_face, warm_target, mask, strength=0.6)
    # 红色通道应向暖光目标靠拢上升，蓝色通道下降
    assert float(adjusted[:, :, 2].mean()) > float(cool_face[:, :, 2].mean())
    assert float(adjusted[:, :, 0].mean()) < float(cool_face[:, :, 0].mean())

    png_out = tmp_path / "out.png"
    jpg_out = tmp_path / "out.jpg"
    imwrite_unicode(png_out, adjusted, ai_watermark=True)
    imwrite_unicode(jpg_out, adjusted, ai_watermark=False)

    with Image.open(png_out) as im_png:
        assert "AI-Generated" in (im_png.info.get("Comment") or "")
        assert "MTools" in (im_png.info.get("Software") or "")
    with Image.open(jpg_out) as im_jpg:
        exif = im_jpg.getexif()
        assert "MTools" in str(exif.get(0x0131, ""))


def test_tracking_frame_skip_and_target_selection() -> None:
    svc = FaceSwapService.__new__(FaceSwapService)
    svc._lock = MagicMock()
    call_count = 0

    sample_kps = ARCFACE_DST_112.copy()
    f_left = DetectedFace(
        bbox=np.array([40.0, 50.0, 120.0, 150.0], dtype=np.float32),
        kps=sample_kps,
        score=0.92,
        embedding=np.eye(1, 512, 0, dtype=np.float32).reshape(-1),
    )
    f_right_big = DetectedFace(
        bbox=np.array([220.0, 40.0, 380.0, 240.0], dtype=np.float32),
        kps=sample_kps + np.array([200.0, 0.0], dtype=np.float32),
        score=0.98,
        embedding=np.eye(1, 512, 1, dtype=np.float32).reshape(-1),
    )

    def _fake_detect(_frame, det_thresh=0.5, **_kwargs):
        nonlocal call_count
        call_count += 1
        return [
            DetectedFace(f_left.bbox.copy(), f_left.kps.copy(), f_left.score, f_left.embedding.copy()),
            DetectedFace(f_right_big.bbox.copy(), f_right_big.kps.copy(), f_right_big.score, f_right_big.embedding.copy()),
        ]

    svc.detector = MagicMock()
    svc.detector.detect.side_effect = _fake_detect

    tracker = FaceTrackState(detect_interval=3)
    dummy_frame = np.zeros((320, 480, 3), dtype=np.uint8)
    for _ in range(6):
        faces = svc._detect_with_tracking_locked(dummy_frame, tracker)
        assert len(faces) == 2
    # 6 帧且 interval=3，底层检测器仅触发 2 次（帧 0 与帧 3）
    assert call_count == 2

    # 多人目标选择验证
    largest = svc._select_target_faces_locked(
        dummy_frame, faces, target_mode="largest", target_index=0, target_ref_emb=None, similarity_threshold=0.3
    )
    assert len(largest) == 1 and largest[0].center_x > 250

    idx_first = svc._select_target_faces_locked(
        dummy_frame, faces, target_mode="index", target_index=0, target_ref_emb=None, similarity_threshold=0.3
    )
    assert len(idx_first) == 1 and idx_first[0].center_x < 150

    ref_match = svc._select_target_faces_locked(
        dummy_frame, faces, target_mode="reference", target_index=0, target_ref_emb=f_left.embedding, similarity_threshold=0.5
    )
    assert len(ref_match) == 1 and ref_match[0].center_x < 150


def test_face_swap_view_tabs_drop_and_registry(tmp_path: Path) -> None:
    register_all_tools()
    for tid in ("image.face_swap", "video.face_swap"):
        assert tid in TOOL_ID_MAP
        assert tid in TOOL_GUIDES
    assert "face_swap" in CAPABILITIES["mtools_image"]["actions"]
    assert "face_swap" in CAPABILITIES["mtools_video"]["actions"]
    assert DEFAULT_FACE_SWAP_MODEL_KEY in FACE_SWAP_MODELS

    page = MagicMock()
    page.overlay = []
    page.controls = []
    page.theme_mode = ft.ThemeMode.DARK
    page.window = MagicMock(width=1200, height=800)

    cfg = ConfigService()
    view = FaceSwapView(
        page=page,
        config_service=cfg,
        image_service=ImageService(cfg),
        ffmpeg_service=FFmpegService(cfg),
        initial_tab="image",
    )
    try:
        assert view.active_tab == "image"
        view.switch_tab("live")
        assert view.active_tab == "live"
        assert view.live_stage.visible is True
        assert view.has_input() is True

        # 拖入视频自动切到视频页并进入队列
        vid = tmp_path / "clip.mp4"
        vid.write_bytes(b"fake")
        img = tmp_path / "src.png"
        Image.new("RGB", (64, 64), (120, 130, 140)).save(img)

        import asyncio
        from unittest.mock import AsyncMock, patch

        fp_img = ft.FilePickerFile(id=1, name="src.png", path=str(img), size=128)
        fp_vid = ft.FilePickerFile(id=2, name="clip.mp4", path=str(vid), size=256)

        with patch("views.image.face_swap_view.pick_files", new=AsyncMock(return_value=[fp_img])):
            asyncio.run(view._on_pick_target_ref_face())
            assert view.target_ref_path == img
            asyncio.run(view._on_pick_target_images())
            assert img in view.target_image_files

        with patch("views.image.face_swap_view.pick_files", new=AsyncMock(return_value=[fp_vid])):
            asyncio.run(view._on_pick_target_videos())
            assert vid in view.target_video_files

        view._on_clear_target_images()
        view._on_clear_target_videos()
        assert view.image_file_list.empty_placeholder() is not None
        assert view.video_file_list.empty_placeholder() is not None

        view.add_files([fp_img])  # 兼容 FilePickerFile 与 DropzoneFile
        assert view.source_path == img

        view.add_files([fp_vid])
        assert view.active_tab == "video"
        assert len(view.target_video_files) == 1
        assert view.has_input() is True

        # 校验推流弹窗树满足全部 Flutter 布局不变量
        from tests.test_ui_layout_audit import _walk_layout_violations

        view._open_live_stream_dialog()
        assert page.show_dialog.called
        dlg = page.show_dialog.call_args[0][0]
        assert not _walk_layout_violations(dlg)
    finally:
        view.cleanup()


def test_local_mjpeg_stream_server_and_ffmpeg_live_pusher_commands() -> None:
    import threading
    import time
    import httpx
    from services.face_swap_service import (
        FFmpegLivePusher,
        LocalMjpegStreamServer,
        build_stream_target_url,
        encode_frame_jpeg_bytes,
    )

    assert (
        build_stream_target_url("rtmp://live.example.com/app/", "secret_key")
        == "rtmp://live.example.com/app/secret_key"
    )
    assert (
        build_stream_target_url("udp://127.0.0.1:12345?pkt_size=1316", "")
        == "udp://127.0.0.1:12345?pkt_size=1316"
    )
    with pytest.raises(ValueError):
        build_stream_target_url("http://invalid-push-scheme.example.com")

    # RTMP 自动注入静音 AAC 音轨与 FLV 封装
    rtmp_pusher = FFmpegLivePusher("ffmpeg", "rtmp://live.example.com/app/key", 1280, 720, fps=25, bitrate="2500k", hw_encoder="h264_videotoolbox")
    rtmp_cmd = rtmp_pusher._build_command("h264_videotoolbox")
    assert "anullsrc=channel_layout=stereo:sample_rate=44100" in rtmp_cmd
    assert "flv" in rtmp_cmd and "h264_videotoolbox" in rtmp_cmd

    # UDP / SRT 使用低延迟 mpegts 封装
    udp_pusher = FFmpegLivePusher("ffmpeg", "udp://127.0.0.1:12345", 1281, 721, fps=30, bitrate="4000k")
    assert udp_pusher.width == 1280 and udp_pusher.height == 720  # 奇数分辨率自动对齐偶数
    udp_cmd = udp_pusher._build_command("libx264")
    assert "mpegts" in udp_cmd and "zerolatency" in udp_cmd

    # 本地 HTTP-MJPEG 多路流端到端实测
    srv = LocalMjpegStreamServer(host="127.0.0.1", port=0)
    url = srv.start()
    try:
        base = url.rsplit("/", 1)[0]
        token = url.split("token=", 1)[1] if "token=" in url else ""
        assert token, "MJPEG stream URL should include per-session token"
        with httpx.Client(timeout=5.0) as client:
            # 未携带 token 应被拒绝 (403)
            assert client.get(f"{base}/").status_code == 403
            r_html = client.get(f"{base}/?token={token}")
            assert r_html.status_code == 200 and "/stream.mjpg" in r_html.text
            r_health = client.get(f"{base}/health?token={token}")
            assert r_health.status_code == 200 and r_health.json()["ok"] is True

            jpg = encode_frame_jpeg_bytes(np.full((120, 160, 3), (40, 120, 200), dtype=np.uint8))

            def _feeder():
                for _ in range(5):
                    time.sleep(0.05)
                    srv.push_jpeg(jpg)

            threading.Thread(target=_feeder, daemon=True).start()
            with client.stream("GET", url) as resp:
                assert resp.status_code == 200
                assert "multipart/x-mixed-replace" in resp.headers.get("content-type", "")
                collected = bytearray()
                for chunk in resp.iter_bytes():
                    collected += chunk
                    if b"\xff\xd8" in collected and len(collected) >= len(jpg):
                        break
                assert b"--frame" in collected and b"image/jpeg" in collected
    finally:
        srv.stop()


def test_fp16_upcast_and_search_button_hidden_in_face_swap_and_immersive_exit() -> None:
    rng = np.random.default_rng(7)
    w16 = rng.standard_normal((16, 8)).astype(np.float16)
    graph = _pb_field_bytes(2, b"fp16_g") + _pb_field_bytes(5, _make_tensor_proto("w", [16, 8], w16, fp16=True))
    model_fp16 = _pb_field_varint(1, 7) + _pb_field_bytes(7, graph)
    upcasted = _upcast_fp16_onnx_to_fp32_bytes(model_fp16)
    assert upcasted is not None and len(upcasted) > len(model_fp16)
    assert _upcast_fp16_onnx_to_fp32_bytes(upcasted) is None
    assert _compile_ane_fused_inswapper_fp16(model_fp16) is not None
    assert _compile_ane_fused_inswapper_fp16(upcasted) is None

    static_det = _make_static_640_scrfd_onnx_bytes(upcasted)
    assert len(static_det) > 0

    # 验证进入 AI 换脸子工具、以及进出「纯净视图」/ 停止摄像头后，右下角全局浮动搜索按钮始终严格隐藏
    from views.main_view import MainView

    page = MagicMock()
    page.overlay = []
    page.services = []
    page.controls = []
    page.route = "/"
    page.theme_mode = ft.ThemeMode.DARK
    page.window = MagicMock(width=1200, height=800, full_screen=False)

    cfg = ConfigService()
    mv = MainView(page, cfg)
    assert mv.search_entry.visible is not False  # 首页推荐网格可见

    mv.handle_route_change("/image/face_swap")
    assert mv.search_entry.visible is False  # 进入 AI 换脸后必须隐藏

    sub = mv.content_container.content
    assert isinstance(sub, FaceSwapView)
    sub._set_immersive_mode(True)
    assert mv.search_entry.visible is False
    sub._set_immersive_mode(False)
    assert mv.search_entry.visible is False  # 退出纯净视图仍在子工具内，搜索按钮绝不能重新冒出
    sub._stop_live_camera()
    assert mv.search_entry.visible is False

    sub._on_back_click()
    assert mv.search_entry.visible is True  # 返回一级分类网格后正常恢复显示
    sub.cleanup()


def test_ane_slice_concat_reflection_exact_equivalence() -> None:
    import onnxruntime as ort

    def _make_vi_f32(name: str, dims: list[int]) -> bytes:
        sh = b"".join(_pb_field_bytes(1, _pb_field_varint(1, d)) for d in dims)
        tt = _pb_field_varint(1, 1) + _pb_field_bytes(2, sh)
        return _pb_field_bytes(1, name.encode()) + _pb_field_bytes(2, _pb_field_bytes(1, tt))

    def _make_i64_init(name: str, vals: list[int]) -> bytes:
        arr = np.asarray(vals, dtype="<i8")
        return (
            _pb_field_varint(1, len(vals))
            + _pb_field_varint(2, 7)
            + _pb_field_bytes(8, name.encode())
            + _pb_field_bytes(9, arr.tobytes())
        )

    def _make_pad_node(name: str, x_in: str, pad_init: str, y_out: str) -> bytes:
        mode_attr = (
            _pb_field_bytes(1, b"mode")
            + _pb_field_varint(20, 3)  # STRING
            + _pb_field_bytes(4, b"reflect")
        )
        return (
            _pb_field_bytes(1, x_in.encode())
            + _pb_field_bytes(1, pad_init.encode())
            + _pb_field_bytes(2, y_out.encode())
            + _pb_field_bytes(3, name.encode())
            + _pb_field_bytes(4, b"Pad")
            + _pb_field_bytes(5, mode_attr)
        )

    rng = np.random.default_rng(123)
    dummy_fp16 = rng.standard_normal((4, 4)).astype(np.float16)
    graph = (
        _pb_field_bytes(2, b"reflect_test")
        + _pb_field_bytes(1, _make_pad_node("pad32", "x32", "onnx::Pad_157", "y32"))
        + _pb_field_bytes(1, _make_pad_node("pad128", "x128", "onnx::Pad_122", "y128"))
        + _pb_field_bytes(5, _make_tensor_proto("dummy_fp16_flag", [4, 4], dummy_fp16, fp16=True))
        + _pb_field_bytes(5, _make_i64_init("onnx::Pad_157", [0, 0, 1, 1, 0, 0, 1, 1]))
        + _pb_field_bytes(5, _make_i64_init("onnx::Pad_122", [0, 0, 3, 3, 0, 0, 3, 3]))
        + _pb_field_bytes(11, _make_vi_f32("x32", [1, 2, 32, 32]))
        + _pb_field_bytes(11, _make_vi_f32("x128", [1, 2, 128, 128]))
        + _pb_field_bytes(12, _make_vi_f32("y32", [1, 2, 34, 34]))
        + _pb_field_bytes(12, _make_vi_f32("y128", [1, 2, 134, 134]))
    )
    opset = _pb_field_bytes(1, b"") + _pb_field_varint(2, 13)
    raw_model = _pb_field_varint(1, 7) + _pb_field_bytes(8, opset) + _pb_field_bytes(7, graph)

    compiled = _compile_ane_fused_inswapper_fp16(raw_model)
    assert compiled is not None

    x32 = rng.standard_normal((1, 2, 32, 32)).astype(np.float32)
    x128 = rng.standard_normal((1, 2, 128, 128)).astype(np.float32)
    sess = ort.InferenceSession(compiled, providers=["CPUExecutionProvider"])
    y32, y128 = sess.run(["y32", "y128"], {"x32": x32, "x128": x128})

    assert np.array_equal(y32, np.pad(x32, ((0, 0), (0, 0), (1, 1), (1, 1)), mode="reflect"))
    assert np.array_equal(y128, np.pad(x128, ((0, 0), (0, 0), (3, 3), (3, 3)), mode="reflect"))


def test_multi_face_one_to_one_mapping_and_video_role_discovery(tmp_path: Path) -> None:
    from services.face_swap_service import DiscoveredTargetFace, FaceMappingRule
    from tests.test_ui_layout_audit import _walk_layout_violations
    from views.image.face_swap_view import _TargetSlot

    # 1. 验证三人同框时 A->源脸1、B->源脸2 一对一二分无冲突匹配，且未绑定路人 C 不被误换
    svc = FaceSwapService.__new__(FaceSwapService)
    import threading

    svc._lock = threading.RLock()
    svc.emap = np.eye(512, dtype=np.float32)

    emb_a = np.eye(1, 512, 0, dtype=np.float32).reshape(-1)
    emb_b = np.eye(1, 512, 1, dtype=np.float32).reshape(-1)
    emb_c = np.eye(1, 512, 2, dtype=np.float32).reshape(-1)

    src_x = SourceFaceProfile(
        embedding_512=np.eye(1, 512, 10, dtype=np.float32).reshape(-1),
        latent_512=np.eye(1, 512, 10, dtype=np.float32),
        preview_crop_bgr=np.full((112, 112, 3), 80, dtype=np.uint8),
        bbox=np.array([0, 0, 50, 50], dtype=np.float32),
        score=0.99,
    )
    src_y = SourceFaceProfile(
        embedding_512=np.eye(1, 512, 11, dtype=np.float32).reshape(-1),
        latent_512=np.eye(1, 512, 11, dtype=np.float32),
        preview_crop_bgr=np.full((112, 112, 3), 180, dtype=np.uint8),
        bbox=np.array([0, 0, 50, 50], dtype=np.float32),
        score=0.99,
    )

    f_a = DetectedFace(np.array([20.0, 30.0, 90.0, 110.0], dtype=np.float32), ARCFACE_DST_112.copy(), 0.96, emb_a)
    f_b = DetectedFace(np.array([150.0, 30.0, 220.0, 110.0], dtype=np.float32), ARCFACE_DST_112.copy(), 0.95, emb_b)
    f_c = DetectedFace(np.array([280.0, 30.0, 350.0, 110.0], dtype=np.float32), ARCFACE_DST_112.copy(), 0.94, emb_c)

    rules = [
        FaceMappingRule(target_embedding_512=emb_a, source=src_x, target_bbox=f_a.bbox, label="#1"),
        FaceMappingRule(target_embedding_512=emb_b, source=src_y, target_bbox=f_b.bbox, label="#2"),
    ]
    dummy_bgr = np.zeros((240, 400, 3), dtype=np.uint8)
    pairs = svc._match_face_mappings_locked(dummy_bgr, [f_c, f_b, f_a], rules, static_image=True)
    assert len(pairs) == 2
    pair_by_cx = {round(fc.center_x): sp for fc, sp in pairs}
    assert pair_by_cx[round(f_a.center_x)] is src_x
    assert pair_by_cx[round(f_b.center_x)] is src_y
    assert round(f_c.center_x) not in pair_by_cx  # 未绑定人物保持原貌

    # 2. 验证 scan_video_unique_faces 能发现中途入镜的新人物并自动按 512 维特征归并同一个人
    vid_path = tmp_path / "two_actors.avi"
    writer = cv2.VideoWriter(str(vid_path), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (160, 120))
    for i in range(10):
        # 用画面亮度标记前半段与后半段：前 5 帧只有人物 A，后 5 帧人物 A + 中途入镜的人物 B
        val = 40 if i < 5 else 200
        writer.write(np.full((120, 160, 3), val, dtype=np.uint8))
    writer.release()

    def _fake_detect_faces(frame_bgr, det_thresh=0.48, sort_by="left_to_right", with_embeddings=False):
        if float(frame_bgr.mean()) < 120.0:
            return [DetectedFace(f_a.bbox.copy(), f_a.kps.copy(), 0.95, emb_a.copy())]
        return [
            DetectedFace(f_a.bbox.copy(), f_a.kps.copy(), 0.93, emb_a.copy()),
            DetectedFace(f_b.bbox.copy(), f_b.kps.copy(), 0.97, emb_b.copy()),
        ]

    svc.detect_faces = _fake_detect_faces  # type: ignore[method-assign]
    roles = svc.scan_video_unique_faces(vid_path, max_samples=6, merge_sim_threshold=0.40)
    assert len(roles) == 2
    assert roles[0].occurrences >= roles[1].occurrences  # 全程在场的主角排第一

    # 3. 验证 UI 可视化点选映射：无需设置顶部全局源脸，绑定单人映射即可激活开始按钮，且所有新增状态与弹窗满足 Flutter 布局不变量
    page = MagicMock()
    page.overlay = []
    page.controls = []
    page.theme_mode = ft.ThemeMode.DARK
    page.window = MagicMock(width=1200, height=800)

    cfg = ConfigService()
    view = FaceSwapView(
        page=page,
        config_service=cfg,
        image_service=ImageService(cfg),
        ffmpeg_service=FFmpegService(cfg),
        initial_tab="image",
    )
    try:
        img_p = tmp_path / "group.png"
        Image.new("RGB", (320, 200), (90, 110, 130)).save(img_p)
        view.target_image_files.append(img_p)
        view._rebuild_image_list()

        # 未选顶部源脸且尚未绑定人物映射时，不可启动
        assert view.source_path is None
        assert view.has_input() is False

        st = view._get_or_init_image_state(img_p)
        df1 = DiscoveredTargetFace("f1", "#1", emb_a, src_x.preview_crop_bgr, f_a.bbox, f_a.kps, 0.96)
        df2 = DiscoveredTargetFace("f2", "#2", emb_b, src_y.preview_crop_bgr, f_b.bbox, f_b.kps, 0.95)
        st.slots = [
            _TargetSlot("s1", "#1", df1, "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="),
            _TargetSlot("s2", "#2", df2, "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="),
        ]
        st.detected = True
        ch_x = view._register_source_choice(label="源脸甲", path=img_p, profile=src_x, avatar_url=st.slots[0].avatar_url)
        view._apply_bound_choice_to_slot("image", 0, ch_x)

        assert view.has_input() is True  # 仅通过画面一对一绑定即可直接运行，无需强迫选顶部全局脸
        assert view.mapping_override_banner.visible is True
        assert not _walk_layout_violations(view)

        # 校验视频角色映射状态与源脸绑定选择弹窗、多人源图选脸弹窗均零布局违例
        view.switch_tab("video")
        view.target_video_files.append(vid_path)
        view._rebuild_video_list()
        vst = view._get_or_init_video_state(vid_path)
        vst.current_frame_faces = [df1, df2]
        vst.current_frame_slot_indices = view._merge_discovered_faces_into_video_roster(vst, [df1, df2])
        vst.detected_any = True
        view._apply_bound_choice_to_slot("video", 1, ch_x)
        assert view.has_input() is True
        assert not _walk_layout_violations(view)

        view._open_slot_source_chooser_dialog("video", 1, vst.roster_slots[1])
        dlg_chooser = page.show_dialog.call_args[0][0]
        assert not _walk_layout_violations(dlg_chooser)

        view._open_multi_face_source_picker_dialog("video", 0, vst.roster_slots[0], img_p, [src_x, src_y])
        dlg_multi = page.show_dialog.call_args[0][0]
        assert not _walk_layout_violations(dlg_multi)

        # 4. 验证小尺寸窗口响应式缩放、收起参数侧栏、大图选脸弹窗与实时拖动抽帧句柄释放
        page.window.width = 900
        page.window.height = 600
        sm_w, sm_h = view._compute_canvas_max_wh("video")
        view._on_toggle_right_sidebar()
        assert view.right_panel.visible is False
        wide_w, _ = view._compute_canvas_max_wh("video")
        assert wide_w > sm_w
        assert sm_h >= 132
        view._on_toggle_right_sidebar()
        assert view.right_panel.visible is True
        assert not _walk_layout_violations(view)

        view._open_zoom_mapping_dialog("video")
        dlg_zoom_v = page.show_dialog.call_args[0][0]
        assert not _walk_layout_violations(dlg_zoom_v)
        view._zoom_dialog_refresh_cb = None
        view._zoom_dialog_base_img = None

        # 触发进度条实时拖动回调，确保常驻 VideoCapture 可正常跳帧并在切页/清理后零泄漏释放
        fake_drag_ev = MagicMock()
        fake_drag_ev.control.value = 6
        view._on_video_slider_dragging(fake_drag_ev)
        view._seek_active_video_to_frame(6)
        assert view._scrub_cap is not None
        view.switch_tab("image")
        assert view._scrub_cap is None and view._active_video_bgr is None  # 切走后立即释放视频预览帧与解码句柄

        view._open_zoom_mapping_dialog("image")
        dlg_zoom_i = page.show_dialog.call_args[0][0]
        assert not _walk_layout_violations(dlg_zoom_i)
        view._zoom_dialog_refresh_cb = None

        # 5. 验证 _run_image_swap_action 与 _run_video_swap_action 全链路导出（含 OutputOptionsPanel.resolve_dir）
        import asyncio
        from unittest.mock import AsyncMock, patch

        fake_svc = MagicMock()
        fake_svc.reproject_source_profile.side_effect = lambda prof: prof

        def _fake_swap_img(src_p, out_p, _src_prof, **_kw):
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes(src_p.read_bytes())
            return out_p, np.full((64, 64, 3), 120, dtype=np.uint8)

        def _fake_swap_vid(src_p, out_p, _src_prof, **_kw):
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes(b"swapped_video")
            return out_p

        fake_svc.swap_image_file.side_effect = _fake_swap_img
        fake_svc.swap_video_file.side_effect = _fake_swap_vid
        view.ffmpeg_service.is_ffmpeg_available = MagicMock(return_value=(True, "ok"))

        with (
            patch("components.model_controls._model_ids", return_value=[]),
            patch.object(view, "_ensure_models_downloaded_and_loaded", new=AsyncMock(return_value=fake_svc)),
        ):
            asyncio.run(view._run_image_swap_action())
            assert fake_svc.swap_image_file.called
            assert view.output_options._last_output is not None and view.output_options._last_output.exists()

            view.switch_tab("video")
            asyncio.run(view._run_video_swap_action())
            assert fake_svc.swap_video_file.called
            assert view.output_options._last_output is not None and view.output_options._last_output.exists()
    finally:
        view.cleanup()






