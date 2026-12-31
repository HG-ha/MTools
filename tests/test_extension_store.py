"""Extensions share data paths and preserve working binaries across failed jobs."""

import tempfile
import threading
import time
import unittest
import weakref
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from services.extension_store import ExtensionStore, get_extension_store
from services.model_store import ACTIVE_DOWNLOAD_STATES


class ExtensionStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = SimpleNamespace(get_data_dir=lambda: self.root)
        self.store = ExtensionStore(self.config)
        self.enterContext(patch.object(self.store, '_ensure_idle'))

    def wait(self, job):
        end = time.monotonic() + 3
        while job.state in ACTIVE_DOWNLOAD_STATES and time.monotonic() < end:
            time.sleep(.01)
        self.assertNotIn(job.state, ACTIVE_DOWNLOAD_STATES)

    def populate(self, root, key, data):
        for path in self.store.binaries(key, root):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    @staticmethod
    def version(path, key):
        if not path.is_file():
            raise FileNotFoundError(str(path))
        return path.read_bytes().decode()

    def test_repair_publishes_all_files_only_after_validation(self):
        self.populate(self.store.root/'ffmpeg', 'ffmpeg', b'old')
        def install(key, staging, progress):
            self.populate(staging/'tools'/key, key, b'new')
            return True, 'done'
        self.store._install = install
        self.store._version = self.version
        job = self.store.start('ffmpeg')
        self.wait(job)
        self.assertEqual(job.state, 'complete')
        self.assertTrue(all(p.read_bytes() == b'new' for p in self.store.binaries('ffmpeg')))
        self.assertEqual(self.store.inspect('ffmpeg').state, 'installed')
        self.assertFalse(list(self.store.root.glob('.install-*')))
        self.store.delete('ffmpeg')
        self.assertFalse((self.store.root/'ffmpeg').exists())

    def test_incomplete_download_preserves_existing_installation(self):
        self.populate(self.store.root/'ffmpeg', 'ffmpeg', b'old')
        def install(key, staging, progress):
            file = self.store.binaries(key, staging/'tools'/key)[0]
            file.parent.mkdir(parents=True)
            file.write_bytes(b'incomplete')
            return True, 'installer claimed success'
        self.store._install = install
        self.store._version = self.version
        job = self.store.start('ffmpeg')
        self.wait(job)
        self.assertEqual(job.state, 'error')
        self.assertTrue(all(p.read_bytes() == b'old' for p in self.store.binaries('ffmpeg')))
        self.assertFalse(list(self.store.root.glob('.install-*')))

    def test_duplicate_and_cancel_do_not_replace_working_binaries(self):
        self.populate(self.store.root/'ffmpeg', 'ffmpeg', b'old')
        entered, proceed = threading.Event(), threading.Event()
        def install(key, staging, progress):
            self.populate(staging/'tools'/key, key, b'new')
            entered.set()
            proceed.wait(2)
            return True, 'done'
        self.store._install = install
        self.store._version = self.version
        job = self.store.start('ffmpeg')
        self.assertTrue(entered.wait(1))
        self.assertIs(self.store.start('ffmpeg'), job)
        with self.assertRaises(RuntimeError):
            self.store.delete('ffmpeg')
        self.store.cancel('ffmpeg')
        proceed.set()
        self.wait(job)
        self.assertEqual(job.state, 'cancelled')
        self.assertTrue(all(p.read_bytes() == b'old' for p in self.store.binaries('ffmpeg')))

    def test_external_tools_are_detected_but_never_uninstalled(self):
        external = self.root/'system'
        self.populate(external, 'ffmpeg', b'system binary')
        binaries = self.store.binaries('ffmpeg', external)
        with patch('services.extension_store.FFmpegService.get_ffmpeg_path', return_value=str(binaries[0])), \
             patch('services.extension_store.FFmpegService.get_ffprobe_path', return_value=str(binaries[1])):
            self.store._version = self.version
            info = self.store.inspect('ffmpeg')
            self.assertEqual(info.state, 'external')
            self.assertFalse(info.managed)
        self.store.delete('ffmpeg')
        self.assertTrue(all(p.exists() for p in binaries))

    def test_storage_change_uses_new_root_and_platform_specific_catalog(self):
        self.assertEqual(get_extension_store(self.config).root, self.root/'tools')
        directory = self.root/'changed'
        self.config.get_data_dir = lambda: directory
        self.assertEqual(get_extension_store(self.config).root, directory/'tools')
        with patch('services.extension_store.platform.system', return_value='Darwin'):
            self.assertEqual(self.store.inspect('mozjpeg').state, 'unsupported')
            with self.assertRaises(ValueError):
                self.store.start('mozjpeg')
        with self.assertRaises(ValueError):
            self.store.delete('../other')

    def test_wrapping_extension_and_compression_rows_have_bounded_children(self):
        import flet as ft
        from components.extension_manager import ExtensionManager
        from services.image_service import ImageService
        from views.image.compress_view import ImageCompressView
        self.config.get_output_dir = lambda: self.root
        page = Mock()
        controls = [ExtensionManager(page, self.config), ImageCompressView(page, self.config, ImageService(self.config))]
        def visit(control):
            if isinstance(control, ft.Row) and control.wrap:
                self.assertFalse(any(child.expand for child in control.controls),
                                 'Expanded children cannot be placed in a wrapping row')
            for child in getattr(control, 'controls', []):
                visit(child)
            content = getattr(control, 'content', None)
            if isinstance(content, ft.Control):
                visit(content)
        for control in controls:
            visit(control)

    def test_processing_task_blocks_replacement(self):
        store = ExtensionStore(self.config)
        runtime = Mock()
        runtime._model_task_active = True
        with patch('services.model_store.get_model_store', return_value=SimpleNamespace(_runtimes=[weakref.ref(runtime)])):
            with self.assertRaisesRegex(RuntimeError, '处理任务'):
                store.start('ffmpeg')
            self.assertFalse(store.jobs)

    def test_update_preserves_rollback_backup_and_allows_instant_bidirectional_swap(self):
        import json

        # 初始安装 b8001
        self.populate(self.store.root / 'llama_cpp', 'llama_cpp', b'bin-b8001')
        (self.store.root / 'llama_cpp' / 'manifest.json').write_text(
            json.dumps({'tag': 'b8001', 'backend': 'metal'}), encoding='utf-8'
        )
        self.store._version = self.version
        info_v1 = self.store.inspect('llama_cpp')
        self.assertEqual(info_v1.installed_tag, 'b8001')
        self.assertFalse(info_v1.can_rollback)

        # 更新至 b8050 -> 自动将 b8001 保留至 .rollback/llama_cpp
        def install_v2(key, staging, progress):
            cand = staging / 'tools' / key
            self.populate(cand, key, b'bin-b8050')
            (cand / 'manifest.json').write_text(json.dumps({'tag': 'b8050', 'backend': 'metal'}), encoding='utf-8')
            return True, 'done'

        self.store._install = install_v2
        job = self.store.start('llama_cpp')
        self.wait(job)
        self.assertEqual(job.state, 'complete')

        info_v2 = self.store.inspect('llama_cpp')
        self.assertEqual(info_v2.installed_tag, 'b8050')
        self.assertTrue(info_v2.can_rollback)
        self.assertEqual(info_v2.rollback_tag, 'b8001')

        # 离线秒级回退至 b8001，同时 b8050 互换至备份槽，支持再次切回
        rb_info = self.store.rollback('llama_cpp')
        self.assertEqual(rb_info.installed_tag, 'b8001')
        self.assertTrue(all(p.read_bytes() == b'bin-b8001' for p in self.store.binaries('llama_cpp')))
        self.assertTrue(rb_info.can_rollback)
        self.assertEqual(rb_info.rollback_tag, 'b8050')

        # 删除扩展时连同回退备份一并清理干净
        self.store.delete('llama_cpp')
        self.assertFalse(self.store.rollback_dir('llama_cpp').exists())

    def test_llama_cpp_github_accel_mirror_priority_local_proxy_and_magic_validation(self):
        from services.github_accel_service import DEFAULT_MIRRORS, LocalGithubAccelProxy

        self.assertTrue(len(DEFAULT_MIRRORS) >= 4)
        raw_api = 'https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=12'
        raw_dl = 'https://github.com/ggml-org/llama.cpp/releases/download/b8100/llama-b8100-bin-win-vulkan-x64.zip'

        # 1) 国内网络 + 开启了本机 GitHub 加速隧道：本机隧道排第一，随后是公开加速镜像，官方直连排最后
        fake_proxy = SimpleNamespace(proxy_url='http://127.0.0.1:18443')
        with (
            patch.object(LocalGithubAccelProxy, 'instance', return_value=fake_proxy),
            patch('utils.network_utils.check_needs_proxy', return_value=True),
        ):
            api_cands = ExtensionStore._build_github_candidates(raw_api, for_api=True)
            dl_cands = ExtensionStore._build_github_candidates(raw_dl, for_api=False)

        self.assertEqual(api_cands[0], ('本机GitHub加速', raw_api, 'http://127.0.0.1:18443'))
        self.assertTrue(api_cands[1][1].startswith('https://gh-proxy.org/'))
        # ghfast.top 不支持 api.github.com（403），必须在 API 候选中被过滤，在资产下载候选中保留
        self.assertFalse(any('ghfast.top' in u for _, u, _ in api_cands))
        self.assertTrue(any('ghfast.top' in u for _, u, _ in dl_cands))
        self.assertEqual(dl_cands[-1], ('官方直连', raw_dl, None))

        # 2) 下载容错：若第一个镜像返回 HTTP 200 的 HTML 错误页，魔数校验应自动拦截并切换到下一个返回真 ZIP 的镜像
        html_fake = b'<!DOCTYPE html><html>Rate limited</html>' + b' ' * 512
        real_zip = b'PK\x03\x04' + b'\x00' * 600

        class FakeStream:
            def __init__(self, payload: bytes):
                self.headers = {'content-length': str(len(payload))}
                self._payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                return None

            def iter_bytes(self, chunk_size=65536):
                yield self._payload

        class FakeClient:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def stream(self, method, url):
                if url.startswith('https://gh-proxy.org/'):
                    return FakeStream(html_fake)
                return FakeStream(real_zip)

        self.store.root.mkdir(parents=True, exist_ok=True)
        dest_zip = self.store.root / 'llama-test.zip'
        msgs = []
        import hashlib

        with (
            patch.object(LocalGithubAccelProxy, 'instance', return_value=SimpleNamespace(proxy_url='')),
            patch('utils.network_utils.check_needs_proxy', return_value=True),
            patch('services.extension_store.httpx.Client', FakeClient),
        ):
            self.store._download_with_fallback(
                raw_dl,
                dest_zip,
                lambda r, m: msgs.append(m),
                'b8100',
                expected_sha256=hashlib.sha256(real_zip).hexdigest(),
            )

        self.assertTrue(dest_zip.is_file())
        self.assertEqual(dest_zip.read_bytes(), real_zip)
        self.assertTrue(any('EdgeOne' in m or 'gh-proxy' in m for m in msgs))
