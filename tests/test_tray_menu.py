"""Tray MCP actions must reflect the real server and persist shared settings."""

import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from components.tray_menu import McpTrayController
from components.custom_title_bar import CustomTitleBar


class TrayMenuTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.values = {'mcp_enabled': False}
        self.config = SimpleNamespace(get_config_value=lambda k,d=None:self.values.get(k,d),
                                      set_config_value=self.save)
        self.service = SimpleNamespace(is_running=False, get_last_error=lambda:None,
            get_endpoint_url=lambda:'http://127.0.0.1:8790/mcp', sync_with_config=self.sync,
            restart=Mock(return_value=(True,'restarted')))
        self.jobs = []
        self.copy, self.notify, self.changed = Mock(), Mock(), Mock()
        self.control = McpTrayController(self.config, lambda:self.service, self.dispatch,
                                         self.copy, self.notify, self.changed)

    def save(self, key, value):
        self.values[key] = value
        return True

    def sync(self):
        self.service.is_running = self.values['mcp_enabled']
        return self.service.is_running, 'synced'

    def dispatch(self, action):
        self.jobs.append(asyncio.create_task(action()))

    def entry(self, key):
        return next(e for e in self.control.entries() if e.key==key)

    async def test_toggle_is_serial_and_status_and_actual_endpoint_follow_service(self):
        self.control.toggle()
        self.control.toggle()
        self.assertEqual(len(self.jobs),1)
        self.assertFalse(self.entry('mcp_toggle').enabled)
        await self.jobs[-1]
        self.assertTrue(self.values['mcp_enabled'])
        self.assertTrue(self.entry('mcp_toggle').checked)
        self.assertIn('运行中',self.entry('mcp_status').label)
        self.control.copy_endpoint()
        self.copy.assert_called_once_with('http://127.0.0.1:8790/mcp')
        self.control.toggle()
        await self.jobs[-1]
        self.assertFalse(self.values['mcp_enabled'])
        self.assertFalse(self.entry('mcp_copy').enabled)
        self.assertIn('已停止',self.entry('mcp_status').label)

    async def test_start_failure_is_visible_and_retry_uses_the_same_service(self):
        self.service.sync_with_config = Mock(return_value=(False,'bind failed'))
        self.service.get_last_error = lambda:'bind failed'
        self.control.toggle()
        await self.jobs[-1]
        self.assertIn('启动失败',self.entry('mcp_status').label)
        self.assertTrue(self.entry('mcp_restart').enabled)
        self.notify.assert_called_once_with('bind failed')
        self.control.restart()
        await self.jobs[-1]
        self.service.restart.assert_called_once()

    async def test_windows_menu_adapter_accepts_callbacks_and_updates_checkmark(self):
        bar = CustomTitleBar.__new__(CustomTitleBar)
        bar.tray_icon = Mock()
        bar._tray_controller = self.control
        with patch('components.custom_title_bar.sys.platform','win32'):
            bar._refresh_tray_menu()
            items = {str(item.text):item for item in bar.tray_icon.menu.items}
            item = items['启用 MCP 服务']
            self.assertFalse(item.checked)
            item(None)
            await self.jobs[-1]
            bar._refresh_tray_menu()
            items = {str(item.text):item for item in bar.tray_icon.menu.items}
            self.assertTrue(items['启用 MCP 服务'].checked)
            self.assertIn('MCP：运行中',items)
