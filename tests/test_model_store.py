"""Model files must survive retries, cancellation and reuse by different tools."""
import gc
import gzip
import io
from pathlib import Path
import tarfile
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import weakref
from unittest.mock import patch

import flet as ft
import httpx

from components.workspace_ui import FileWorkspaceColumn
from components.model_manager import ModelManager
from services.model_store import (ACTIVE_DOWNLOAD_STATES, ModelSpec, ModelStore, Resource,
                                 DownloadJob, build_catalog, get_model_store, vocal_model_path)
from services.config_service import ConfigService
from views.settings_view import SettingsView


class ModelStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def store(self, handler):
        return ModelStore(self.root, lambda: httpx.Client(transport=httpx.MockTransport(handler)))

    def wait_job(self, job):
        deadline = time.monotonic() + 3
        while job.state in ACTIVE_DOWNLOAD_STATES and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertNotIn(job.state, ACTIVE_DOWNLOAD_STATES)

    def test_catalog_covers_files_and_legacy_vocal_directory(self):
        catalog = build_catalog(self.root)
        self.assertEqual(len(catalog), 62)
        self.assertIn("faceswap:inswapper_128_fp16", catalog)
        self.assertIn("faceswap:inswapper_128_gfpgan", catalog)
        self.assertIn("faceswap:inswapper_128_fp32", catalog)
        self.assertTrue(all(
            len(r.fallback_urls) >= 2 and "modelscope.cn" in r.url
            for r in catalog["faceswap:inswapper_128_fp16"].resources
        ))
        self.assertTrue(all(spec.resources and all(r.url.startswith("https://") for r in spec.resources)
                            for spec in catalog.values()))
        spec = catalog["vocal:kim_vocal_2"]
        legacy = spec.resources[0].aliases[0]
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"existing")
        store = ModelStore(self.root)
        self.assertEqual(store.inventory(spec), ("downloaded", 8))
        cfg = SimpleNamespace(get_data_dir=lambda: self.root)
        self.assertEqual(vocal_model_path(cfg, legacy.name), legacy)
        store.delete(spec.id)
        self.assertFalse(legacy.exists())

    def test_multifile_retry_preserves_completed_resource(self):
        requests = []
        fail = True

        def respond(request):
            requests.append(request.url.path)
            if request.url.path == "/b" and fail:
                return httpx.Response(503)
            return httpx.Response(200, content=b"model")

        store = self.store(respond)
        spec = ModelSpec("test:multi", "multi", "test", "Multi", 1, "", (
            Resource(self.root / "a", "https://test/a"), Resource(self.root / "b", "https://test/b")))
        store.catalog = {spec.id: spec}
        job = store.start(spec.id)
        self.wait_job(job)
        self.assertEqual(job.state, "error")
        self.assertEqual(store.inventory(spec)[0], "partial")
        fail = False
        self.wait_job(store.start(spec.id))
        self.assertEqual(store.inventory(spec)[0], "downloaded")
        self.assertEqual(requests, ["/a", "/b", "/b"])
        self.assertFalse(list(self.root.glob(".download-*")))

    def test_cancel_and_duplicate_download_do_not_publish_partial_file(self):
        started, proceed = threading.Event(), threading.Event()

        class SlowStream(httpx.SyncByteStream):
            def __iter__(self):
                started.set()
                proceed.wait(2)
                yield b"x" * (512 * 1024)

        store = self.store(lambda _: httpx.Response(200, stream=SlowStream()))
        spec = ModelSpec("test:cancel", "cancel", "test", "Cancel", 1, "", (
            Resource(self.root / "model", "https://test/model"),))
        store.catalog = {spec.id: spec}
        job = store.start(spec.id)
        self.assertTrue(started.wait(1))
        self.assertIs(store.start(spec.id), job)
        with self.assertRaises(RuntimeError):
            store.delete(spec.id)
        job.cancel.set()
        proceed.set()
        self.wait_job(job)
        self.assertEqual(job.state, "cancelled")
        self.assertFalse(spec.resources[0].path.exists())
        self.assertFalse(list(self.root.glob(".download-*")))

    def test_http_compression_does_not_confuse_file_length_validation(self):
        payload = b"model contents" * 100
        compressed = gzip.compress(payload)
        store = self.store(lambda _: httpx.Response(200, headers={
            "content-encoding": "gzip", "content-length": str(len(compressed))}, content=compressed))
        spec = ModelSpec("test:gzip", "gzip", "test", "Compressed", 1, "", (
            Resource(self.root / "model", "https://test/model"),))
        store.catalog = {spec.id: spec}
        job = store.start(spec.id)
        self.wait_job(job)
        self.assertEqual(job.state, "complete")
        self.assertEqual(spec.resources[0].path.read_bytes(), payload)

    def test_truncated_response_and_unsafe_archive_are_rejected(self):
        store = self.store(lambda _: httpx.Response(200, headers={"content-length": "9"}, content=b"bad"))
        spec = ModelSpec("test:bad", "bad", "test", "Bad", 1, "", (
            Resource(self.root / "bad", "https://test/bad"),))
        store.catalog = {spec.id: spec}
        job = store.start(spec.id)
        self.wait_job(job)
        self.assertEqual(job.state, "error")
        self.assertFalse(self.root.joinpath("bad").exists())
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            member = tarfile.TarInfo("../escape.txt")
            member.size = 1
            archive.addfile(member, io.BytesIO(b"x"))
        store = self.store(lambda _: httpx.Response(200, content=data.getvalue()))
        spec = ModelSpec("test:archive", "archive", "test", "Archive", 1, "", (
            Resource(self.root / "dict", "https://test/archive", archive=True),))
        store.catalog = {spec.id: spec}
        job = store.start(spec.id)
        self.wait_job(job)
        self.assertEqual(job.state, "error")
        self.assertFalse(self.root.joinpath("dict").exists())
        self.assertFalse(self.root.joinpath("escape.txt").exists())

    def test_archive_is_extracted_and_runtime_use_blocks_deletion(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            member = tarfile.TarInfo("package/dict/words.txt")
            member.size = 1
            archive.addfile(member, io.BytesIO(b"x"))
        store = self.store(lambda _: httpx.Response(200, content=data.getvalue()))
        spec = ModelSpec("test:archive", "archive", "test", "Archive", 1, "", (
            Resource(self.root / "dict", "https://test/archive", archive=True),))
        store.catalog = {spec.id: spec}
        job = store.start(spec.id)
        self.wait_job(job)
        self.assertEqual(job.state, "complete")
        self.assertEqual(store.inventory(spec), ("downloaded", 1))
        class Tool:
            loaded = True
        view = Tool()
        store.register_tool(view, lambda v: spec.id, lambda v: v.loaded, lambda v: False, lambda v: None)
        with self.assertRaises(RuntimeError):
            store.delete(spec.id)
        reference = weakref.ref(view)
        del view
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(store.delete(spec.id), 1)

    def test_file_workspace_empty_selected_clear_transition(self):
        callback = lambda _: None
        column = FileWorkspaceColumn(on_empty_click=callback)
        for content in [ft.Column([ft.Icon(ft.Icons.VIDEO_FILE), ft.Text("未选择文件")]),
                        ft.Column([ft.Text("点击选择照片")]), ft.Row([ft.Text("点击上方按钮添加图片进行批量裁剪")])]:
            placeholder = ft.Container(content, height=180)
            column.controls = [placeholder]
            column.before_update()
            self.assertIsNone(column.scroll)
            self.assertTrue(placeholder.expand)
            self.assertIsNone(placeholder.height)
            self.assertIs(placeholder.on_click, callback)
            column.controls = [ft.Container(ft.Row([ft.Text("selected.mp4")]))]
            column.before_update()
            self.assertEqual(column.scroll, ft.ScrollMode.AUTO)

    def test_manager_filters_and_counts_local_models(self):
        cfg = SimpleNamespace(get_data_dir=lambda: self.root, get_models_dir=lambda: self.root / "models")
        manager = ModelManager(SimpleNamespace(), cfg, "inpaint")
        self.assertEqual(len(manager.rows.controls), 2)
        manager.search.value = "不存在的模型"
        manager.refresh()
        self.assertEqual(len(manager.rows.controls), 1)
        manager.search.value = ""
        manager.status.value = "downloaded"
        manager.refresh()
        self.assertEqual(len(manager.rows.controls), 1)

    def test_queue_limits_concurrency_and_cancels_pending_job(self):
        proceed = threading.Event()
        self.addCleanup(proceed.set)
        active, peak = 0, 0
        started = threading.Event()
        counter_lock = threading.Lock()

        def respond(request):
            nonlocal active, peak
            with counter_lock:
                active += 1
                peak = max(active, peak)
                if active == 2:
                    started.set()
            proceed.wait(2)
            with counter_lock:
                active -= 1
            return httpx.Response(200, content=b"file")

        store = self.store(respond)
        store.catalog = {f"test:{i}": ModelSpec(f"test:{i}", str(i), "test", str(i), 1, "", (
            Resource(self.root / str(i), f"https://test/{i}"),)) for i in range(4)}
        jobs = [store.start(key) for key in store.catalog]
        self.assertTrue(started.wait(1))
        self.assertEqual(jobs[2].state, "queued")
        self.assertEqual(jobs[3].state, "queued")
        store.cancel("test:2")
        self.assertEqual(jobs[2].state, "cancelled")
        proceed.set()
        for job in jobs:
            self.wait_job(job)
        self.assertLessEqual(peak, 2)
        self.assertFalse(self.root.joinpath("2").exists())
        self.assertTrue(self.root.joinpath("3").exists())

    def test_bulk_delete_handles_shared_files_as_one_selection(self):
        store = ModelStore(self.root)
        shared = Resource(self.root / "shared", "https://test/shared")
        shared.path.write_bytes(b"shared")
        specs = [ModelSpec(f"test:{i}", str(i), "test", str(i), 1, "", (shared,)) for i in range(2)]
        store.catalog = {spec.id: spec for spec in specs}
        self.assertEqual(store.delete(specs[0].id), 0)
        self.assertTrue(shared.path.exists())
        self.assertEqual(store.delete_many([spec.id for spec in specs]), 1)
        self.assertFalse(shared.path.exists())

    def test_model_location_follows_config_and_preserves_configured_path(self):
        real = self.root / "real"
        real.mkdir()
        alias = self.root / "configured-alias"
        alias.symlink_to(real, target_is_directory=True)
        config = ConfigService.__new__(ConfigService)
        config.config = {"data_dir": str(alias)}
        store = get_model_store(config)
        manager = ModelManager(SimpleNamespace(), config)
        self.assertEqual(store.data_dir, alias)
        self.assertEqual(config.get_models_dir(), alias / "models")
        self.assertIn(str(alias / "models"), manager.location_text.value)
        config.config["data_dir"] = str(real)
        self.assertIs(get_model_store(config), store)
        self.assertIn(str(real / "models"), ModelManager(SimpleNamespace(), config).location_text.value)
        config.config["data_dir"] = str(self.root / "new-location")
        new_store = get_model_store(config)
        new_manager = ModelManager(SimpleNamespace(), config)
        self.assertIsNot(new_store, store)
        self.assertIn(str(config.get_models_dir()), new_manager.location_text.value)
        self.assertTrue(all(resource.path.is_relative_to(config.get_models_dir())
                            for spec in new_store.catalog.values() for resource in spec.resources))

    def test_select_all_applies_to_filter_and_preserves_hidden_selections(self):
        cfg = SimpleNamespace(get_data_dir=lambda: self.root, get_models_dir=lambda: self.root / "models")
        manager = ModelManager(SimpleNamespace(), cfg, "inpaint")
        with patch.object(ft.Control, "update", lambda self: None):
            manager._toggle_filtered(None)
            original = manager.selected.copy()
            self.assertEqual(len(original), 1)
            manager.category.value = "enhance"
            manager._filter(None)
            manager._toggle_filtered(None)
            self.assertEqual(len(manager.selected), 7)
            self.assertIn("筛选外 1 个", manager.selection_text.value)
            manager._toggle_filtered(None)
            self.assertEqual(manager.selected, original)
            manager._clear_selected(None)
            self.assertFalse(manager.selected)

    def test_storage_change_waits_for_queued_or_active_downloads(self):
        config = ConfigService.__new__(ConfigService)
        config.config = {"data_dir": str(self.root)}
        store = get_model_store(config)
        key = next(iter(store.catalog))
        store.jobs[key] = DownloadJob()
        notices = []
        view = SimpleNamespace(config_service=config, _page=SimpleNamespace(update=lambda: None),
            dir_type_radio=ft.RadioGroup(content=ft.Column()), browse_button=ft.Button(),
            _show_snackbar=lambda *args: notices.append(args))
        self.assertFalse(SettingsView._storage_change_available(view))
        self.assertTrue(notices)
        self.assertEqual(config.get_data_dir(), self.root)
        store.cancel(key)
        self.assertTrue(SettingsView._storage_change_available(view))

    def test_modelscope_primary_falls_back_to_huggingface_on_failure_or_html(self):
        visited = []

        def respond(request):
            visited.append(str(request.url))
            if "modelscope.cn" in str(request.url):
                return httpx.Response(404, content=b"not uploaded yet")
            if "hf-mirror.com" in str(request.url):
                return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=b"<html>error</html>")
            return httpx.Response(200, headers={"content-type": "application/octet-stream"}, content=b"\x08\x06onnx-payload")

        store = self.store(respond)
        spec = ModelSpec(
            "faceswap:test",
            "test",
            "faceswap",
            "Test FaceSwap",
            1,
            "",
            (
                Resource(
                    self.root / "model.onnx",
                    "https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/face_swap/model.onnx",
                    fallback_urls=(
                        "https://hf-mirror.com/repo/resolve/main/model.onnx",
                        "https://huggingface.co/repo/resolve/main/model.onnx",
                    ),
                ),
            ),
        )
        store.catalog = {spec.id: spec}
        job = store.start(spec.id)
        self.wait_job(job)
        self.assertEqual(job.state, "complete")
        self.assertEqual(spec.resources[0].path.read_bytes(), b"\x08\x06onnx-payload")
        self.assertEqual(len(visited), 3)
        self.assertIn("modelscope.cn", visited[0])
        self.assertIn("hf-mirror.com", visited[1])
        self.assertIn("huggingface.co", visited[2])


if __name__ == "__main__":
    unittest.main()
