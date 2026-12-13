"""Backend-neutral tray actions, with MCP operations kept off the UI thread."""

import asyncio
from dataclasses import dataclass
import io
from pathlib import Path
import threading
from typing import Callable, Optional

from PIL import Image, ImageDraw


def compose_tray_icon_image(
    icon_path: str | Path,
    *,
    mcp_running: bool = False,
    size: int = 64,
) -> Image.Image:
    """生成带可选右上角 MCP 运行小绿点的抗锯齿托盘/状态栏图标（4 倍超采样平滑缩放）。"""
    ss = 4
    canvas_sz = max(16, int(size)) * ss
    base_img: Optional[Image.Image] = None
    try:
        p = Path(icon_path)
        if p.is_file():
            with Image.open(p) as raw:
                base_img = raw.convert("RGBA").resize((canvas_sz, canvas_sz), Image.Resampling.LANCZOS)
    except Exception:
        base_img = None

    if base_img is None:
        base_img = Image.new("RGBA", (canvas_sz, canvas_sz), (0, 0, 0, 0))
        d0 = ImageDraw.Draw(base_img)
        pad0 = int(canvas_sz * 0.08)
        d0.rounded_rectangle(
            (pad0, pad0, canvas_sz - pad0, canvas_sz - pad0),
            radius=int(canvas_sz * 0.22),
            fill=(102, 126, 234, 255),
        )

    if mcp_running:
        overlay = Image.new("RGBA", (canvas_sz, canvas_sz), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        dot_r = int(round(canvas_sz * 0.108))
        halo_w = max(2, int(round(canvas_sz * 0.032)))
        margin = int(round(canvas_sz * 0.025))
        cx = canvas_sz - dot_r - halo_w - margin
        cy = dot_r + halo_w + margin

        # 外层深色描边环，保证在深浅色系统托盘与蓝色图标角上均干净醒目
        outer_r = dot_r + halo_w
        draw.ellipse(
            (cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r),
            fill=(20, 24, 31, 240),
        )
        # 精致小巧的翠绿状态圆点 (#22C55E)
        draw.ellipse(
            (cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r),
            fill=(34, 197, 94, 255),
        )
        base_img = Image.alpha_composite(base_img, overlay)

    return base_img.resize((size, size), Image.Resampling.LANCZOS)


def compose_tray_icon_png_bytes(
    icon_path: str | Path,
    *,
    mcp_running: bool = False,
    size: int = 72,
) -> bytes:
    """生成 PNG 字节流供 macOS NSStatusBar Retina 图标动态更新。"""
    img = compose_tray_icon_image(icon_path, mcp_running=mcp_running, size=size)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@dataclass(frozen=True)
class TrayAction:
    key: str
    label: str
    action: Callable | None = None
    enabled: bool = True
    checked: bool | None = None


class McpTrayController:
    def __init__(self, config, get_service, dispatch, copy, notify, changed, open_settings=None):
        self.config = config
        self.get_service = get_service
        self.dispatch = dispatch
        self.copy = copy
        self.notify = notify
        self.changed = changed
        self.open_settings = open_settings
        self._lock = threading.Lock()
        self._message = ''

    def is_mcp_running(self) -> bool:
        service = self.get_service()
        return bool(service and service.is_running)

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
            entries.append(TrayAction('mcp_endpoint', f'地址：{service.get_endpoint_url()}', self.copy_endpoint, not busy))
        elif service and service.get_last_error():
            entries.append(TrayAction('mcp_error', str(service.get_last_error())[:90], enabled=False))
        entries.extend([
            TrayAction('mcp_toggle', '启用 MCP 服务', self.toggle, bool(service) and not busy, enabled),
            TrayAction('mcp_restart', '重启 MCP 服务', self.restart, enabled and bool(service) and not busy),
            TrayAction('mcp_copy', '复制 MCP 连接地址', self.copy_endpoint, running and not busy),
        ])
        if callable(self.open_settings):
            entries.append(TrayAction('mcp_settings', 'MCP 服务设置…', self.open_settings, True))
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
