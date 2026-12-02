"""Backend-neutral tray actions, with MCP operations kept off the UI thread."""

import asyncio
from dataclasses import dataclass
import threading
from typing import Callable


@dataclass(frozen=True)
class TrayAction:
    key: str
    label: str
    action: Callable | None = None
    enabled: bool = True
    checked: bool | None = None


class McpTrayController:
    def __init__(self, config, get_service, dispatch, copy, notify, changed):
        self.config = config
        self.get_service = get_service
        self.dispatch = dispatch
        self.copy = copy
        self.notify = notify
        self.changed = changed
        self._lock = threading.Lock()
        self._message = ''

    def entries(self):
        service = self.get_service()
        running = bool(service and service.is_running)
        enabled = bool(self.config and self.config.get_config_value('mcp_enabled', False))
        busy = self._lock.locked()
        if busy:
            status = self._message
        elif running:
            status = '运行中'
        elif service and service.get_last_error():
            status = '启动失败'
        else:
            status = '已停止' if service else '服务未就绪'
        entries = [TrayAction('mcp_status', f'MCP：{status}', enabled=False)]
        if running:
            entries.append(TrayAction('mcp_endpoint', service.get_endpoint_url(), enabled=False))
        elif service and service.get_last_error():
            entries.append(TrayAction('mcp_error', str(service.get_last_error())[:90], enabled=False))
        entries.extend([
            TrayAction('mcp_toggle', '启用 MCP 服务', self.toggle, bool(service) and not busy, enabled),
            TrayAction('mcp_restart', '重启 MCP 服务', self.restart, enabled and bool(service) and not busy),
            TrayAction('mcp_copy', '复制 MCP 连接地址', self.copy_endpoint, running and not busy),
        ])
        return entries

    def copy_endpoint(self):
        service = self.get_service()
        if service and service.is_running:
            self.copy(service.get_endpoint_url())

    def toggle(self):
        self._schedule(False)

    def restart(self):
        self._schedule(True)

    def _schedule(self, restart):
        service = self.get_service()
        if service is None or not self._lock.acquire(blocking=False):
            return
        enabled = True if restart else not bool(self.config.get_config_value('mcp_enabled', False))
        self._message = '正在重启…' if restart else '正在启动…' if enabled else '正在停止…'
        self.changed()

        async def operate():
            try:
                def apply():
                    if not restart and not self.config.set_config_value('mcp_enabled', enabled):
                        raise RuntimeError('MCP 设置保存失败')
                    return service.restart() if restart else service.sync_with_config()
                ok, message = await asyncio.to_thread(apply)
                if enabled and not ok:
                    self.notify(message)
            except Exception as exc:
                self.notify(f'MCP 操作失败：{exc}')
            finally:
                self._lock.release()
                self.changed()
        try:
            self.dispatch(operate)
        except Exception:
            self._lock.release()
            self.changed()
            raise
