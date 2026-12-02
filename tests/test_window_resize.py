"""Top-edge resizing must reach the OS without moving or unmaximizing windows."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import flet as ft
import pytest

from components.window_resize import TopResizeArea


@pytest.mark.parametrize("index,edge", [
    (0, ft.WindowResizeEdge.TOP_LEFT),
    (1, ft.WindowResizeEdge.TOP),
    (2, ft.WindowResizeEdge.TOP_RIGHT),
])
async def test_top_handles_start_native_resize(index, edge):
    window = ft.Window()
    window.start_resizing = AsyncMock()
    area = TopResizeArea(SimpleNamespace(window=window))
    await area.controls[index].on_pan_start(None)
    window.start_resizing.assert_awaited_once_with(edge)
    assert area.height == 6 and area.left == area.right == area.top == 0
    assert area.controls[1].expand
    assert area.controls[1].mouse_cursor == ft.MouseCursor.RESIZE_UP_DOWN


@pytest.mark.parametrize("state", [dict(maximized=True), dict(full_screen=True), dict(resizable=False)])
async def test_resize_is_inactive_when_os_disallows_it(state):
    window = ft.Window(**state)
    window.start_resizing = AsyncMock()
    area = TopResizeArea(SimpleNamespace(window=window))
    area.before_update()
    assert not area.visible
    await area.controls[1].on_pan_start(None)
    window.start_resizing.assert_not_awaited()
    window.maximized = window.full_screen = False
    window.resizable = True
    area.before_update()
    assert area.visible
