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

            # 生成视频气泡应包含「软件内预览」按钮且打开软件内视频播放器灯箱
            vid_bubble = view._build_message_bubble(session["messages"][3])
            vid_btns = [
                c for c in _walk_controls(vid_bubble)
                if isinstance(c, ft.FilledTonalButton) and c.content == "软件内预览"
            ]
            self.assertEqual(len(vid_btns), 1)
            vid_btns[0].on_click(None)
            self.assertEqual(len(page.overlay), 1)
            close_media_preview(page)


if __name__ == "__main__":
    unittest.main()
