import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import flet as ft

from components.model_controls import ModelToolView, attach_model_management, model_action


class Tool(ModelToolView):
    def __init__(self):
        super().__init__()
        self._page = Mock()
        self.config_service = Mock()
        self.selected_files = ["sample.png"]
        self.process_button = ft.Button("处理")
        self.model_dropdown = ft.Dropdown(value="sample")
        self.progress_text = ft.Text()
        self.progress_bar = ft.ProgressBar()
        self.session = None
        self.processed = []
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.disposal = Mock()
        self.cancel_hook = Mock()
        attach_model_management(self, "enhance")

    async def prepare_models(self):
        if self.session is None:
            self.session = object()

    @model_action
    async def process(self):
        self.processed.append(self.session)
        self.started.set()
        await self.finish.wait()

    def _request_active_cancel(self):
        self.cancel_hook()

    def _release_sessions(self):
        self.session = None

    def _dispose_tool(self):
        self.disposal()


class ModelLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.resource = Mock()
        self.spec = SimpleNamespace(id="enhance:sample", name="示例", size_mb=1, resources=[self.resource])
        self.store = Mock(catalog={self.spec.id: self.spec})
        self.enterContext(patch("components.model_controls.get_model_store", return_value=self.store))
        self.tool = Tool()

    async def test_reuse_then_release_and_reenter(self):
        view = self.tool
        self.assertIsNone(view.session)
        view.finish.set()
        await view.process()
        await view.process()
        self.assertIs(view.processed[0], view.processed[1])
        view.will_unmount()
        self.assertIsNone(view.session)
        await view.process()
        self.assertEqual(len(view.processed), 2)
        view.did_mount()
        await view.process()
        self.assertIsNot(view.processed[0], view.processed[2])

    async def test_double_click_and_leave_during_inference(self):
        view = self.tool
        running = asyncio.create_task(view.process())
        await view.started.wait()
        await view.process()
        self.assertEqual(len(view.processed), 1)
        self.assertTrue(view.model_dropdown.disabled)
        view.cleanup()
        self.assertIsNotNone(view.session)
        view.disposal.assert_not_called()
        view.finish.set()
        await running
        self.assertIsNone(view.session)
        view.disposal.assert_called_once()

    async def test_tab_switch_during_preparation_keeps_running(self):
        """切换左侧标签（will_unmount -> did_mount）不应中断模型准备或处理任务。"""
        view = self.tool
        gate = asyncio.Event()
        original_prepare = view.prepare_models

        async def prepare():
            gate.set()
            await view.finish.wait()
            await original_prepare()

        view.prepare_models = prepare
        running = asyncio.create_task(view.process())
        await gate.wait()
        view.will_unmount()
        self.assertFalse(view._attached)
        self.assertFalse(view._left_tool)
        view.cancel_hook.assert_not_called()
        view.did_mount()
        self.assertTrue(view._attached)
        view.finish.set()
        await running
        self.assertEqual(len(view.processed), 1)
        self.assertIsNotNone(view.session)
        self.assertFalse(view.process_button.disabled)

    async def test_cleanup_during_preparation_aborts_and_disposes(self):
        """显式关闭/退出工具（cleanup）在模型准备阶段应安全中止并清理资源。"""
        view = self.tool
        gate = asyncio.Event()
        original_prepare = view.prepare_models

        async def prepare():
            gate.set()
            await view.finish.wait()
            await original_prepare()

        view.prepare_models = prepare
        running = asyncio.create_task(view.process())
        await gate.wait()
        view.cleanup()
        view.cancel_hook.assert_called_once()
        view.finish.set()
        await running
        self.assertEqual(view.processed, [])
        self.assertIsNone(view.session)
        view.disposal.assert_called_once()

    async def test_tab_switch_during_inference_keeps_running_and_resumes_updates(self):
        """处理中切到其他标签再切回：任务继续运行，离页时不向游离控件发补丁，切回后恢复实时刷新；若在离页状态下完工则释放模型。"""
        view = self.tool
        running = asyncio.create_task(view.process())
        await view.started.wait()
        view._page.update.reset_mock()

        # 切换到其他标签页
        view.will_unmount()
        self.assertFalse(view._attached)
        self.assertFalse(view._left_tool)
        view.cancel_hook.assert_not_called()
        view.progress_bar.value = 0.5
        view.safe_update_controls(view.progress_bar, view.progress_text)
        view._page.update.assert_not_called()

        # 切回当前标签页后，安全刷新立即恢复
        view.did_mount()
        self.assertTrue(view._attached)
        view.progress_bar.value = 0.75
        view.safe_update_controls(view.progress_bar, view.progress_text)
        view._page.update.assert_called_once_with(view.progress_bar, view.progress_text)

        # 再次切到其他标签并在后台完工 -> 不报错且释放驻留模型
        view.will_unmount()
        view.finish.set()
        await running
        self.assertIsNone(view.session)
        self.assertFalse(view.process_button.disabled)
        view.disposal.assert_not_called()

    async def test_cancelled_handler_waits_for_worker_before_releasing(self):
        view = self.tool
        running = asyncio.create_task(view.process())
        await view.started.wait()
        running.cancel()
        await asyncio.sleep(0)
        self.assertFalse(running.done())
        self.assertIsNotNone(view.session)
        view.finish.set()
        with self.assertRaises(asyncio.CancelledError):
            await running
        self.assertIsNone(view.session)

    async def test_leave_while_confirming_download(self):
        self.resource.existing.return_value = None
        running = asyncio.create_task(self.tool.process())
        await asyncio.sleep(0)
        self.tool.will_unmount()
        await running
        self.store.start.assert_not_called()
        self.assertIsNone(self.tool.session)
        self.assertFalse(self.tool.process_button.disabled)

    async def test_first_use_download_continues_processing(self):
        self.resource.existing.return_value = None
        self.store.start.return_value = SimpleNamespace(state="complete")
        view = self.tool
        view.finish.set()
        running = asyncio.create_task(view.process())
        await asyncio.sleep(0)
        dialog = view._page.show_dialog.call_args.args[0]
        accept = dialog.actions[-1]
        await accept.on_click(SimpleNamespace(control=accept))
        await running
        self.store.start.assert_called_once_with(self.spec.id)
        self.assertEqual(view.processed, [view.session])
        self.assertIsNotNone(view.session)

    async def test_video_interpolation_target_fps_ui_and_tab_switch_progress(self):
        """回归：VideoInterpolationView 支持指定帧率模式，且处理期间切标签再切回不会中断或卡死进度条。"""
        from pathlib import Path
        import tempfile
        from views.media.video_interpolation_view import VideoInterpolationView

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            cfg_store: dict = {}
            cfg = SimpleNamespace(
                get_config_value=lambda k, d=None: cfg_store.get(k, d),
                set_config_value=lambda k, v: cfg_store.__setitem__(k, v),
                get_data_dir=lambda: tmp_p / "data",
                get_output_dir=lambda: tmp_p / "out",
            )
            ff = SimpleNamespace(
                is_ffmpeg_available=lambda: (True, "ffmpeg"),
                safe_probe=lambda _p: {
                    "streams": [{"codec_type": "video", "width": 1920, "height": 1080, "avg_frame_rate": "24/1"}],
                    "format": {"duration": "10.0"},
                },
            )
            page = Mock()
            page.overlay = []
            page.run_task = Mock()

            with patch("components.model_controls.get_model_store", return_value=self.store):
                view = VideoInterpolationView(page, cfg, ff)

            self.assertEqual(view._rate_mode, "target_fps")
            self.assertEqual(view._get_current_target_fps(), 60.0)
            self.assertTrue(view.target_fps_panel.visible)
            self.assertFalse(view.multiplier_panel.visible)

            clip = tmp_p / "demo.mp4"
            clip.write_bytes(b"fake")
            view.selected_files = [clip]
            view._update_file_list()
            self.assertIn("24.00 fps → 60 fps", view.multiplier_hint_text.value)
            self.assertIn("2.50x", view.multiplier_hint_text.value)

            # 切换至按倍率模式再切回指定帧率
            view._on_rate_mode_change("multiplier")
            self.assertFalse(view.target_fps_panel.visible)
            self.assertTrue(view.multiplier_panel.visible)
            self.assertIn("48.00 fps", view.multiplier_hint_text.value)
            view._on_rate_mode_change("target_fps")
            self.assertTrue(view.target_fps_panel.visible)

            # 模拟处理期间切换左侧标签再切回：进度应持续更新并最终完成
            step1 = asyncio.Event()
            step2_gate = asyncio.Event()
            captured_target_fps: list = []

            def fake_process_single(input_path, output_dir, multiplier, quality, output_format, idx, total, target_fps=None):
                captured_target_fps.append(target_fps)
                view._update_progress(0.25, "正在处理 (1/1)", input_path.name, "已输出 15/60 帧 · 20.0 FPS")
                loop.call_soon_threadsafe(step1.set)
                import time
                deadline = time.monotonic() + 5.0
                while not step2_gate.is_set() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertFalse(view._left_tool)
                view._update_progress(0.75, "正在处理 (1/1)", input_path.name, "已输出 45/60 帧 · 22.0 FPS")
                time.sleep(0.4)

            loop = asyncio.get_running_loop()
            view._process_single_video = fake_process_single
            view._model_task_active = True
            view.is_processing = True

            task = asyncio.create_task(view._process_task([clip], None))
            await asyncio.wait_for(step1.wait(), timeout=3.0)
            await asyncio.sleep(0.35)
            self.assertEqual(view.stage_text.value, "已输出 15/60 帧 · 20.0 FPS")

            # 切走标签页再切回来
            view.will_unmount()
            self.assertFalse(view._attached)
            self.assertFalse(view._left_tool)
            view.did_mount()
            self.assertTrue(view._attached)
            step2_gate.set()

            await asyncio.wait_for(task, timeout=5.0)
            self.assertEqual(captured_target_fps, [60.0])
            self.assertEqual(view.progress_bar.value, 1.0)
            self.assertIn("处理完成", view.progress_text.value)
            self.assertFalse(view.is_processing)

    def test_update_dialogs_keep_full_release_notes_in_scrollable_listview(self):
        """回归：三处自动更新弹窗均不得截断超过 500 字的更新日志，且必须使用单层 ListView 滚动展示完整内容。"""
        from types import SimpleNamespace as NS
        import main as app_main
        from views.main_view import MainView
        from views.settings_view import SettingsView

        long_notes = "\n".join(f"- 更新条目 {i}: 新增功能与体验优化说明内容" for i in range(1, 60))
        self.assertGreater(len(long_notes), 1000)
        info = NS(
            latest_version="v0.2.11",
            release_notes=long_notes,
            download_url="https://example.com/release",
            release_url="https://example.com/release",
        )

        def _extract_markdown_and_listview(dlg):
            md_list, lv_list = [], []
            def walk(ctrl):
                if isinstance(ctrl, ft.Markdown):
                    md_list.append(ctrl)
                if isinstance(ctrl, ft.ListView):
                    lv_list.append(ctrl)
                for attr in ("content", "controls"):
                    val = getattr(ctrl, attr, None)
                    if isinstance(val, list):
                        for child in val:
                            walk(child)
                    elif val is not None and not isinstance(val, (str, int, float, bool)):
                        walk(val)
            walk(dlg.content)
            return md_list, lv_list

        # 1. src/main.py 启动弹窗
        p1 = Mock()
        cfg1 = SimpleNamespace(get_config_value=lambda k, d=None: d, set_config_value=lambda k, v: None)
        app_main._show_startup_update_dialog(p1, cfg1, info)
        dlg1 = p1.show_dialog.call_args.args[0]
        mds1, lvs1 = _extract_markdown_and_listview(dlg1)
        self.assertEqual(len(lvs1), 1)
        self.assertEqual(mds1[0].value, long_notes)

        # 2. MainView 自动更新弹窗
        mv = MainView.__new__(MainView)
        mv._page = Mock()
        mv.config_service = cfg1
        mv._show_update_dialog(info)
        dlg2 = mv._page.show_dialog.call_args.args[0]
        mds2, lvs2 = _extract_markdown_and_listview(dlg2)
        self.assertEqual(len(lvs2), 1)
        self.assertEqual(mds2[0].value, long_notes)

        # 3. SettingsView 检查更新弹窗
        sv = SettingsView.__new__(SettingsView)
        sv._page = Mock()
        sv._saved_page = sv._page
        sv.config_service = cfg1
        sv._show_update_dialog(info)
        dlg3 = sv._page.show_dialog.call_args.args[0]
        mds3, lvs3 = _extract_markdown_and_listview(dlg3)
        self.assertEqual(len(lvs3), 1)
        self.assertEqual(mds3[0].value, long_notes)
