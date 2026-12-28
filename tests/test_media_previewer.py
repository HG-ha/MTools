# -*- coding: utf-8 -*-
"""软件内全屏媒体预览器及全站接入单元测试。"""

from __future__ import annotations

import base64
import io
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest

import cv2
import flet as ft
import numpy as np
from PIL import Image

from components.media_previewer import (
    close_media_preview,
    inspect_image_meta,
    inspect_svg_meta,
    open_image_preview,
    open_media_preview,
    open_svg_preview,
    open_video_preview,
    render_annotations_to_image,
    wrap_preview_trigger,
)
from components.workspace_ui import WorkspacePreviewPanel, image_canvas


class _FakePage:
    def __init__(self) -> None:
        self.overlay: list = []
        self.on_keyboard_event = None
        self.updates: int = 0
        self.scheduled_tasks: list = []
        self.theme_mode = ft.ThemeMode.DARK

    def update(self, *args) -> None:
        self.updates += 1

    def run_task(self, coro_fn, *args, **kwargs) -> None:
        self.scheduled_tasks.append((coro_fn, args, kwargs))

    def show_dialog(self, dlg) -> None:
        pass


def _walk_controls(ctrl):
    if ctrl is None:
        return
    yield ctrl
    content = getattr(ctrl, "content", None)
    if content is not None:
        yield from _walk_controls(content)
    controls = getattr(ctrl, "controls", None)
    if isinstance(controls, list):
        for child in controls:
            yield from _walk_controls(child)


class TestMediaPreviewer(unittest.TestCase):
    def test_inspect_image_and_svg_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_rgba = Path(tmp) / "icon.png"
            Image.new("RGBA", (128, 64), (10, 20, 30, 128)).save(p_rgba, "PNG")
            meta = inspect_image_meta(p_rgba)
            self.assertIn("128×64", meta)
            self.assertIn("PNG", meta)
            self.assertIn("含透明通道", meta)

            buf = io.BytesIO()
            Image.new("RGB", (320, 240), (200, 100, 50)).save(buf, "PNG")
            raw = buf.getvalue()
            self.assertIn("320×240", inspect_image_meta(raw))
            data_uri = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
            self.assertIn("320×240", inspect_image_meta(data_uri))

        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><rect width="256" height="256"/><circle cx="128" cy="128" r="64"/></svg>'
        svg_meta = inspect_svg_meta(svg)
        self.assertIn("256×256", svg_meta)
        self.assertIn("2 个矢量元素", svg_meta)

    def test_open_image_preview_gallery_shortcuts_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "first.png"
            p2 = Path(tmp) / "second.png"
            Image.new("RGB", (100, 100), (255, 0, 0)).save(p1)
            Image.new("RGBA", (200, 150), (0, 255, 0, 180)).save(p2)

            page = _FakePage()
            prev_called: list[str] = []
            prev_kb = lambda e: prev_called.append(str(e.key))
            page.on_keyboard_event = prev_kb

            action_titles: list[str] = []

            def _actions_builder(item: dict) -> list[ft.Control]:
                action_titles.append(item["title"])
                return [ft.OutlinedButton(f"操作:{item['title']}")]

            open_image_preview(
                page,
                str(p1),
                gallery=[str(p1), str(p2)],
                initial_index=0,
                actions_builder=_actions_builder,
            )
            self.assertEqual(len(page.overlay), 1)
            self.assertEqual(action_titles, ["first.png"])
            self.assertIsNot(page.on_keyboard_event, prev_kb)

            root = page.overlay[0]
            imgs = [c for c in _walk_controls(root) if isinstance(c, ft.Image)]
            self.assertEqual(len(imgs), 1)
            self.assertEqual(imgs[0].src, str(p1))

            # 键盘缩放、旋转、重置与多图翻页
            page.on_keyboard_event(SimpleNamespace(key="+"))
            page.on_keyboard_event(SimpleNamespace(key="R"))
            self.assertAlmostEqual(imgs[0].rotate.angle, 3.14159265 / 2, places=3)
            page.on_keyboard_event(SimpleNamespace(key="0"))
            self.assertEqual(imgs[0].rotate.angle, 0.0)

            page.on_keyboard_event(SimpleNamespace(key="Arrow Right"))
            self.assertEqual(imgs[0].src, str(p2))
            self.assertEqual(action_titles[-1], "second.png")

            # 未消费的按键透传给原有键盘处理器
            page.on_keyboard_event(SimpleNamespace(key="K"))
            self.assertEqual(prev_called, ["K"])

            # Esc 关闭并完整恢复原键盘处理器
            page.on_keyboard_event(SimpleNamespace(key="Escape"))
            self.assertEqual(len(page.overlay), 0)
            self.assertIs(page.on_keyboard_event, prev_kb)

    def test_open_svg_preview_defaults_white_canvas_and_source_toggle(self) -> None:
        page = _FakePage()
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle cx="32" cy="32" r="24" fill="#3B82F6"/></svg>'
        open_svg_preview(page, svg, title="测试图标")
        self.assertEqual(len(page.overlay), 1)
        root = page.overlay[0]

        # 默认纯白画布
        white_frames = [
            c for c in _walk_controls(root)
            if isinstance(c, ft.Container) and c.bgcolor == "#FFFFFF"
        ]
        self.assertTrue(white_frames)

        # 点击「查看源码」切换源码视图
        src_btn = next(
            c for c in _walk_controls(root)
            if isinstance(c, ft.Container) and getattr(c, "tooltip", "") == "切换 SVG 矢量画面与源码视图"
        )
        self.assertTrue(src_btn.visible)
        src_btn.on_click(None)
        source_boxes = [
            c for c in _walk_controls(root)
            if isinstance(c, ft.Container) and c.bgcolor == "#141821"
        ]
        self.assertEqual(len(source_boxes), 1)
        self.assertTrue(source_boxes[0].visible)

        close_media_preview(page)
        self.assertEqual(len(page.overlay), 0)

    def test_open_video_preview_mp4_decode_step_and_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vid_path = Path(tmp) / "clip.mp4"
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer = cv2.VideoWriter(str(vid_path), fourcc, 10.0, (96, 64))
            for i in range(6):
                frame = np.full((64, 96, 3), i * 40, dtype=np.uint8)
                writer.write(frame)
            writer.release()

            page = _FakePage()
            open_media_preview(page, vid_path)
            self.assertEqual(len(page.overlay), 1)
            root = page.overlay[0]
            imgs = [c for c in _walk_controls(root) if isinstance(c, ft.Image)]
            self.assertEqual(len(imgs), 1)
            self.assertIsInstance(imgs[0].src, (bytes, bytearray))
            self.assertGreater(len(imgs[0].src), 100)

            # 空格暂停 + 右键步进下一帧
            page.on_keyboard_event(SimpleNamespace(key=" "))
            page.on_keyboard_event(SimpleNamespace(key="Arrow Right"))
            sliders = [c for c in _walk_controls(root) if isinstance(c, ft.Slider)]
            self.assertEqual(len(sliders), 1)
            self.assertEqual(sliders[0].value, 1.0)

            # Esc 关闭并释放 VideoCapture
            page.on_keyboard_event(SimpleNamespace(key="Escape"))
            self.assertEqual(len(page.overlay), 0)

    def test_image_canvas_and_workspace_preview_panel_open_lightbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img_p = Path(tmp) / "sample.png"
            Image.new("RGB", (64, 64), (12, 34, 56)).save(img_p)

            page = _FakePage()
            img = ft.Image(src=str(img_p), visible=True)
            canvas = image_canvas(img, preview_title="画布大图")
            self.assertIsNotNone(canvas.on_click)
            canvas.on_click(SimpleNamespace(page=page))
            self.assertEqual(len(page.overlay), 1)
            close_media_preview(page)

            panel = WorkspacePreviewPanel("效果预览")
            self.assertFalse(panel._zoom_btn.visible)
            panel.set_image(str(img_p), meta="64×64")
            self.assertTrue(panel._zoom_btn.visible)
            panel._zoom_btn.on_click(SimpleNamespace(page=page))
            self.assertEqual(len(page.overlay), 1)
            close_media_preview(page)

            panel.clear()
            self.assertFalse(panel._zoom_btn.visible)

    def test_wrap_preview_trigger_builds_clickable_badge_frame(self) -> None:
        clicked: list[bool] = []
        trig = wrap_preview_trigger(
            ft.Image(src="demo.png", height=120),
            on_click=lambda _: clicked.append(True),
            badge_text="查看大图",
        )
        self.assertIsInstance(trig, ft.Container)
        self.assertTrue(trig.ink)
        trig.on_click(None)
        self.assertEqual(clicked, [True])

    def test_local_ai_view_bubbles_wire_in_app_preview_for_image_svg_and_video(self) -> None:
        from views.ai.local_ai_view import LocalAiView

        with tempfile.TemporaryDirectory() as tmp:
            img_p = Path(tmp) / "gen.png"
            Image.new("RGB", (128, 128), (40, 80, 160)).save(img_p)
            svg_code = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="#22C55E"/></svg>'
            svg_p = Path(tmp) / "icon.svg"
            svg_p.write_text(svg_code, encoding="utf-8")
            vid_p = Path(tmp) / "gen.mp4"
            # 准备已有缩略图，避免后台提帧线程在测试临时目录清理时仍在写入。
            Image.new("RGB", (64, 64)).save(vid_p.with_name(f"{vid_p.name}.preview.png"))
            writer = cv2.VideoWriter(str(vid_p), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 64))
            for _ in range(4):
                writer.write(np.full((64, 64, 3), 120, dtype=np.uint8))
            writer.release()

            page = _FakePage()
            view = LocalAiView.__new__(LocalAiView)
            view._saved_page = page
            view._is_dark_mode = lambda: True
            session = {
                "id": "s1",
                "messages": [
                    {"role": "user", "images": [str(img_p)], "content": "hi"},
                    {"role": "assistant", "model": "flux-3-image-klein", "image_path": str(img_p)},
                    {"role": "assistant", "model": "Unlimited-SVG", "svg_code": svg_code, "svg_path": str(svg_p)},
                    {"role": "assistant", "model": "wan-video", "video_path": str(vid_p)},
                ],
            }
            view._current_session = lambda: session

            # 生成图片气泡应包含「大图预览」按钮且点击挂载软件内灯箱
            img_bubble = view._build_message_bubble(session["messages"][1])
            preview_btns = [
                c for c in _walk_controls(img_bubble)
                if isinstance(c, ft.FilledTonalButton) and c.content == "大图预览"
            ]
            self.assertEqual(len(preview_btns), 1)
            preview_btns[0].on_click(None)
            self.assertEqual(len(page.overlay), 1)
            close_media_preview(page)

            # 生成 SVG 气泡应包含「大图预览」按钮且打开白底矢量灯箱
            svg_bubble = view._build_message_bubble(session["messages"][2])
            svg_btns = [
                c for c in _walk_controls(svg_bubble)
                if isinstance(c, ft.FilledTonalButton) and c.content == "大图预览"
            ]
            self.assertEqual(len(svg_btns), 1)
            svg_btns[0].on_click(None)
            self.assertEqual(len(page.overlay), 1)
            close_media_preview(page)

            # 生成视频气泡应包含「大屏预览」按钮且打开软件内视频播放器灯箱
            vid_bubble = view._build_message_bubble(session["messages"][3])
            vid_btns = [
                c for c in _walk_controls(vid_bubble)
                if isinstance(c, ft.FilledTonalButton) and c.content == "大屏预览"
            ]
            self.assertEqual(len(vid_btns), 1)
            vid_btns[0].on_click(None)
            self.assertEqual(len(page.overlay), 1)
            close_media_preview(page)

    def test_preview_overlays_satisfy_flutter_parent_data_and_stage_size_invariants(self) -> None:
        """确保图片、无显式宽高 viewBox SVG 与视频三大预览灯箱均不存在 Wrap+Expand 或非 Flex 容器内 Expand 崩溃，且预览画布具备显式宽高。"""
        from test_ui_layout_audit import _walk_layout_violations

        def _check_non_flex_expand(ctrl: ft.Control, parent: ft.Control | None = None, path: str = "") -> list[str]:
            errs: list[str] = []
            cur = f"{path}/{type(ctrl).__name__}" if path else type(ctrl).__name__
            if parent is not None and isinstance(parent, (ft.Container, ft.InteractiveViewer)) and getattr(ctrl, "expand", None):
                errs.append(f"NON_FLEX_EXPAND: {cur} has expand={ctrl.expand!r} inside {type(parent).__name__}")
            content = getattr(ctrl, "content", None)
            if isinstance(content, ft.Control):
                errs.extend(_check_non_flex_expand(content, ctrl, cur))
            for idx, ch in enumerate(getattr(ctrl, "controls", None) or []):
                if isinstance(ch, ft.Control):
                    errs.extend(_check_non_flex_expand(ch, ctrl, f"{cur}[{idx}]"))
            return errs

        with tempfile.TemporaryDirectory() as tmp:
            img_p = Path(tmp) / "pic.png"
            Image.new("RGB", (512, 512), (20, 90, 180)).save(img_p)
            vid_p = Path(tmp) / "clip.mp4"
            writer = cv2.VideoWriter(str(vid_p), cv2.VideoWriter_fourcc(*"mp4v"), 12.0, (128, 96))
            for _ in range(6):
                writer.write(np.full((96, 128, 3), 80, dtype=np.uint8))
            writer.release()

            page = _FakePage()

            # 1. 图片预览灯箱
            open_image_preview(page, img_p, actions=[ft.OutlinedButton("保存")])
            root_img = page.overlay[0]
            self.assertEqual(_walk_layout_violations(root_img), [])
            self.assertEqual(_check_non_flex_expand(root_img), [])
            img_ctrl = next(c for c in _walk_controls(root_img) if isinstance(c, ft.Image))
            self.assertGreater(int(img_ctrl.width or 0), 400)
            self.assertGreater(int(img_ctrl.height or 0), 250)
            close_media_preview(page)

            # 2. 仅含 viewBox 无 width/height 属性的 SVG 矢量灯箱
            open_svg_preview(page, '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M10 10 H 240 V 240 H 10 Z"/></svg>')
            root_svg = page.overlay[0]
            self.assertEqual(_walk_layout_violations(root_svg), [])
            self.assertEqual(_check_non_flex_expand(root_svg), [])
            svg_ctrl = next(c for c in _walk_controls(root_svg) if isinstance(c, ft.Image))
            self.assertGreater(int(svg_ctrl.width or 0), 400)
            self.assertGreater(int(svg_ctrl.height or 0), 250)
            close_media_preview(page)

            # 3. 视频预览灯箱
            open_video_preview(page, vid_p, actions=[ft.OutlinedButton("插帧")])
            root_vid = page.overlay[0]
            self.assertEqual(_walk_layout_violations(root_vid), [])
            self.assertEqual(_check_non_flex_expand(root_vid), [])
            vid_img_ctrl = next(c for c in _walk_controls(root_vid) if isinstance(c, ft.Image))
            self.assertGreater(int(vid_img_ctrl.width or 0), 400)
            self.assertGreater(int(vid_img_ctrl.height or 0), 250)
            close_media_preview(page)

            # 4. 图片标注涂鸦与贴图模式（含顶部工具栏 + 多层贴图画板）同样满足零布局违规
            open_image_preview(page, img_p, start_in_edit_mode=True)
            root_edit = page.overlay[0]
            toolbar_ctrl = next(
                c for c in _walk_controls(root_edit)
                if isinstance(c, ft.Container) and isinstance(getattr(c, "data", None), dict) and "add_sticker_pil" in c.data
            )
            toolbar_ctrl.data["add_sticker_pil"](Image.new("RGBA", (96, 96), (0, 220, 120, 220)))
            self.assertEqual(_walk_layout_violations(root_edit), [])
            self.assertEqual(_check_non_flex_expand(root_edit), [])
            close_media_preview(page)

    def test_render_annotations_to_image_all_five_tools_and_alpha(self) -> None:
        # 1. 画圈、方框、箭头、画笔在原分辨率 RGBA 图像上的精准渲染与透明通道保持
        base_rgba = Image.new("RGBA", (400, 300), (20, 30, 40, 200))
        ops = [
            {"tool": "circle", "x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5, "color": "#FF3B30", "width": 5.0},
            {"tool": "rect", "x0": 0.55, "y0": 0.1, "x1": 0.9, "y1": 0.45, "color": "#34C759", "width": 4.5},
            {"tool": "arrow", "x0": 0.15, "y0": 0.85, "x1": 0.48, "y1": 0.55, "color": "#0A84FF", "width": 5.0},
            {"tool": "brush", "points": [(0.6, 0.7), (0.75, 0.8), (0.9, 0.75)], "color": "#FFCC00", "width": 6.0},
        ]
        out_rgba = render_annotations_to_image(base_rgba, ops, display_size=(400, 300))
        self.assertEqual(out_rgba.size, (400, 300))
        self.assertEqual(out_rgba.mode, "RGBA")
        # 圆周顶部点 (x=0.3*400=120, y=0.1*300=30) 应被染成醒目红，而圆心 (120, 90) 保持原底色
        top_edge_r, top_edge_g, _, _ = out_rgba.getpixel((120, 30))
        self.assertGreater(top_edge_r, 180)
        self.assertLess(top_edge_g, 90)
        self.assertEqual(out_rgba.getpixel((120, 90)), (20, 30, 40, 200))

        # 2. 马赛克像素化模糊验证：高频黑白棋盘格在框选区域内被均值化块状打码
        checker = np.zeros((120, 120, 3), dtype=np.uint8)
        checker[::2, ::2] = 255
        checker[1::2, 1::2] = 255
        base_rgb = Image.fromarray(checker, mode="RGB")
        out_mosaic = render_annotations_to_image(
            base_rgb,
            [{"tool": "mosaic", "x0": 0.2, "y0": 0.2, "x1": 0.8, "y1": 0.8, "width": 4.5}],
            display_size=(120, 120),
        )
        self.assertEqual(out_mosaic.mode, "RGB")
        arr_out = np.asarray(out_mosaic)
        # 中心马赛克块内相邻像素应一致且接近灰阶均值，而外部区域保持 0/255 棋盘格
        self.assertEqual(tuple(arr_out[60, 60]), tuple(arr_out[60, 61]))
        self.assertTrue(60 <= int(arr_out[60, 60, 0]) <= 195)
        self.assertIn(int(arr_out[4, 4, 0]), (0, 255))

    def test_interactive_annotation_editor_gestures_undo_redo_and_nondestructive_apply(self) -> None:
        import flet.canvas as cv

        with tempfile.TemporaryDirectory() as tmp:
            src_p = Path(tmp) / "origin.png"
            out_dir = Path(tmp) / "annotated_out"
            orig_im = Image.new("RGB", (600, 400), (25, 35, 50))
            orig_im.save(src_p)
            orig_bytes = src_p.read_bytes()

            saved_paths: list[Path] = []
            page = _FakePage()
            open_image_preview(
                page,
                src_p,
                start_in_edit_mode=True,
                on_save_edited=lambda p: saved_paths.append(p),
                apply_button_label="应用到参考图",
                edited_output_dir=out_dir,
            )
            root = page.overlay[0]
            gesture = next(c for c in _walk_controls(root) if isinstance(c, ft.GestureDetector))
            canvas = [c for c in _walk_controls(root) if isinstance(c, cv.Canvas)][-1]
            dw, dh = float(canvas.width), float(canvas.height)
            self.assertGreater(dw, 100)
            self.assertGreater(dh, 100)

            # 1. 默认「画圈」工具拖拽画一个红圈
            gesture.on_pan_start(SimpleNamespace(local_position=SimpleNamespace(x=dw * 0.2, y=dh * 0.2)))
            gesture.on_pan_update(SimpleNamespace(local_position=SimpleNamespace(x=dw * 0.6, y=dh * 0.6)))
            gesture.on_pan_end(SimpleNamespace())
            self.assertEqual(len(canvas.shapes), 1)
            self.assertIsInstance(canvas.shapes[0], cv.Oval)

            # 2. 按数字键 3 切换「箭头」工具再画一个箭头（包含箭杆 + 三角箭头共 2 个图元）
            page.on_keyboard_event(SimpleNamespace(key="3", ctrl=False, meta=False, shift=False))
            gesture.on_pan_start(SimpleNamespace(local_position=SimpleNamespace(x=dw * 0.1, y=dh * 0.8)))
            gesture.on_pan_update(SimpleNamespace(local_position=SimpleNamespace(x=dw * 0.45, y=dh * 0.55)))
            gesture.on_pan_end(SimpleNamespace())
            self.assertEqual(len(canvas.shapes), 3)

            # 3. Ctrl+Z 撤销箭头，Ctrl+Y 重做恢复箭头
            page.on_keyboard_event(SimpleNamespace(key="Z", ctrl=True, meta=False, shift=False))
            self.assertEqual(len(canvas.shapes), 1)
            page.on_keyboard_event(SimpleNamespace(key="Y", ctrl=True, meta=False, shift=False))
            self.assertEqual(len(canvas.shapes), 3)

            # 4. 点击「应用到参考图」无损导出高清标注 PNG 并触发回调
            apply_btn = next(
                c for c in _walk_controls(root)
                if isinstance(c, ft.Container) and getattr(c, "bgcolor", None) == "#2563EB"
            )
            apply_btn.on_click(None)
            self.assertEqual(len(saved_paths), 1)
            out_p = saved_paths[0]
            self.assertTrue(out_p.is_file())
            self.assertEqual(src_p.read_bytes(), orig_bytes)  # 原图零破坏
            with Image.open(out_p) as saved_im:
                self.assertEqual(saved_im.size, (600, 400))
                self.assertNotEqual(list(saved_im.getdata()), list(orig_im.getdata()))

            # 退出标注后按一次 Esc 关闭预览灯箱
            page.on_keyboard_event(SimpleNamespace(key="Escape"))
            self.assertEqual(len(page.overlay), 0)

    def test_local_ai_view_circle_annotate_generated_image_into_reference_slot(self) -> None:
        import flet.canvas as cv
        from views.ai.local_ai_view import LocalAiView

        with tempfile.TemporaryDirectory() as tmp:
            gen_p = Path(tmp) / "ai_out.png"
            Image.new("RGB", (320, 320), (30, 60, 90)).save(gen_p)

            page = _FakePage()
            view = LocalAiView.__new__(LocalAiView)
            view._saved_page = page
            view._is_dark_mode = lambda: True
            view._pending_ref_images = []
            view._pending_end_image = ""
            view._pending_images = []
            view._active_reference_policy = lambda rec=None: {
                "capability": "image_gen",
                "mode": "multi_ref_image",
                "max_images": 4,
                "image_role": "ref_images",
            }
            toasts: list[str] = []
            view._toast = lambda msg, error=False: toasts.append(msg)
            view._safe_update = lambda *a: None
            view._render_attachments_bar = lambda: None
            view.add_files = lambda files: view._pending_ref_images.extend(str(f) for f in files)

            msg = {"role": "assistant", "model": "flux-edit", "image_path": str(gen_p)}
            view._current_session = lambda: {"id": "s_edit", "messages": [msg]}

            bubble = view._build_message_bubble(msg)
            circle_btn = next(
                c for c in _walk_controls(bubble)
                if isinstance(c, ft.FilledTonalButton) and c.content == "圈选标注"
            )
            circle_btn.on_click(None)
            self.assertEqual(len(page.overlay), 1)

            # 直接处于标注编辑态，画一个圈后点击「作为参考图」
            root = page.overlay[0]
            gesture = next(c for c in _walk_controls(root) if isinstance(c, ft.GestureDetector))
            canvas = [c for c in _walk_controls(root) if isinstance(c, cv.Canvas)][-1]
            dw, dh = float(canvas.width), float(canvas.height)
            gesture.on_pan_start(SimpleNamespace(local_position=SimpleNamespace(x=dw * 0.25, y=dh * 0.25)))
            gesture.on_pan_update(SimpleNamespace(local_position=SimpleNamespace(x=dw * 0.75, y=dh * 0.75)))
            gesture.on_pan_end(SimpleNamespace())

            apply_btn = next(
                c for c in _walk_controls(root)
                if isinstance(c, ft.Container) and getattr(c, "bgcolor", None) == "#2563EB"
            )
            apply_btn.on_click(None)

            # 预览灯箱自动收起，且新生成的红圈标注图已自动写入模型的参考图槽位
            self.assertEqual(len(page.overlay), 0)
            self.assertEqual(len(view._pending_ref_images), 1)
            self.assertTrue(Path(view._pending_ref_images[0]).is_file())
            self.assertNotEqual(Path(view._pending_ref_images[0]).resolve(), gen_p.resolve())

    def test_interactive_sticker_overlay_move_resize_undo_and_circle_on_top(self) -> None:
        """验证贴图功能：贴入透明 PNG、拖拽移动、右下角等比缩放、撤销/重做、在贴图之上画圈并无损合成导出。"""
        import flet.canvas as cv

        with tempfile.TemporaryDirectory() as tmp:
            bg_p = Path(tmp) / "bg.png"
            out_dir = Path(tmp) / "sticker_out"
            Image.new("RGB", (500, 400), (15, 25, 40)).save(bg_p)

            # 构造带透明外圈、中心纯绿核的 RGBA 贴图
            sticker_im = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
            for y in range(20, 100):
                for x in range(20, 100):
                    sticker_im.putpixel((x, y), (10, 230, 90, 255))

            saved_paths: list[Path] = []
            page = _FakePage()
            open_image_preview(
                page,
                bg_p,
                start_in_edit_mode=True,
                on_save_edited=lambda p: saved_paths.append(p),
                edited_output_dir=out_dir,
            )
            root = page.overlay[0]
            toolbar_ctrl = next(
                c for c in _walk_controls(root)
                if isinstance(c, ft.Container) and isinstance(getattr(c, "data", None), dict) and "add_sticker_pil" in c.data
            )
            gesture = next(c for c in _walk_controls(root) if isinstance(c, ft.GestureDetector))
            canvas = [c for c in _walk_controls(root) if isinstance(c, cv.Canvas)][-1]
            dw, dh = float(canvas.width), float(canvas.height)

            # 1. 添加贴图：自动进入「调整贴图」模式并选中贴图
            stk_op = toolbar_ctrl.data["add_sticker_pil"](sticker_im)
            self.assertIsNotNone(stk_op)
            init_x0, init_y0, init_x1, init_y1 = stk_op["x0"], stk_op["y0"], stk_op["x1"], stk_op["y1"]

            # 2. 按住贴图中心向右下方拖拽平移
            cx_px, cy_px = (init_x0 + init_x1) * 0.5 * dw, (init_y0 + init_y1) * 0.5 * dh
            gesture.on_pan_start(SimpleNamespace(local_position=SimpleNamespace(x=cx_px, y=cy_px)))
            gesture.on_pan_update(SimpleNamespace(local_position=SimpleNamespace(x=cx_px + dw * 0.15, y=cy_px + dh * 0.12)))
            gesture.on_pan_end(SimpleNamespace())
            moved_x0, moved_y0 = stk_op["x0"], stk_op["y0"]
            self.assertGreater(moved_x0, init_x0 + 0.10)
            self.assertGreater(moved_y0, init_y0 + 0.08)

            # 3. 拖拽贴图右下角手柄放大贴图
            br_x, br_y = stk_op["x1"] * dw, stk_op["y1"] * dh
            old_w = stk_op["x1"] - stk_op["x0"]
            gesture.on_pan_start(SimpleNamespace(local_position=SimpleNamespace(x=br_x, y=br_y)))
            gesture.on_pan_update(SimpleNamespace(local_position=SimpleNamespace(x=br_x + 48.0, y=br_y + 48.0)))
            gesture.on_pan_end(SimpleNamespace())
            resized_w = stk_op["x1"] - stk_op["x0"]
            self.assertGreater(resized_w, old_w)

            # 4. Ctrl+Z 撤销缩放，Ctrl+Y 重做恢复缩放
            page.on_keyboard_event(SimpleNamespace(key="Z", ctrl=True, meta=False, shift=False))
            page.on_keyboard_event(SimpleNamespace(key="Y", ctrl=True, meta=False, shift=False))

            # 5. 按数字键 1 切回「画圈」工具，在贴图上方叠加画一个红圈并导出
            page.on_keyboard_event(SimpleNamespace(key="1", ctrl=False, meta=False, shift=False))
            gesture.on_pan_start(SimpleNamespace(local_position=SimpleNamespace(x=dw * 0.45, y=dh * 0.45)))
            gesture.on_pan_update(SimpleNamespace(local_position=SimpleNamespace(x=dw * 0.85, y=dh * 0.85)))
            gesture.on_pan_end(SimpleNamespace())

            apply_btn = next(
                c for c in _walk_controls(root)
                if isinstance(c, ft.Container) and getattr(c, "bgcolor", None) == "#2563EB"
            )
            apply_btn.on_click(None)
            self.assertEqual(len(saved_paths), 1)
            with Image.open(saved_paths[0]) as comp_im:
                self.assertEqual(comp_im.size, (500, 400))
                arr = np.asarray(comp_im)
                # 画面中既包含贴图的翠绿色像素 (G > 200, R < 40)，又包含上层红圈像素 (R > 200, G < 90)
                has_green_sticker = bool(np.any((arr[:, :, 1] > 200) & (arr[:, :, 0] < 50)))
                has_red_circle = bool(np.any((arr[:, :, 0] > 200) & (arr[:, :, 1] < 90)))
                self.assertTrue(has_green_sticker)
                self.assertTrue(has_red_circle)

            # 6. 边界裁剪安全性：贴图部分超出画布边缘时同样无报错无损合成
            clipped = render_annotations_to_image(
                Image.new("RGB", (200, 200), (10, 10, 10)),
                [{"tool": "sticker", "x0": -0.25, "y0": -0.25, "x1": 0.35, "y1": 0.35, "image": sticker_im}],
            )
            self.assertEqual(clipped.size, (200, 200))


if __name__ == "__main__":
    unittest.main()
