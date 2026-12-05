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
        attach_model_management(self, "enhance")

    async def prepare_models(self):
        if self.session is None:
            self.session = object()

    @model_action
    async def process(self):
        self.processed.append(self.session)
        self.started.set()
        await self.finish.wait()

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

    async def test_leave_during_preparation(self):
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
        view.did_mount()
        view.finish.set()
        await running
        self.assertEqual(view.processed, [])
        self.assertIsNone(view.session)
        self.assertFalse(view.process_button.disabled)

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
