from unittest.mock import Mock

import flet as ft
import pytest

from utils.window_geometry import Rect, fit_window, save_window_state


PRIMARY = Rect(0, 24, 1440, 840)
LEFT = Rect(-1600, -100, 1600, 900)


@pytest.mark.parametrize(("saved", "expected"), [
    ((-1510, -65, 1000, 650), Rect(-1510, -65, 1000, 650)),
    ((2400, 90, 1000, 650), Rect(220, 119, 1000, 650)),
    ((-32000, -32000, 1000, 650), Rect(220, 119, 1000, 650)),
    ((100, -50, 1000, 650), Rect(100, 24, 1000, 650)),
    ((1350, 770, 1000, 650), Rect(440, 214, 1000, 650)),
    ((None, "bad", float("inf"), -1), Rect(185, 94, 1070, 700)),
])
def test_restore_on_current_displays(saved, expected):
    assert fit_window([PRIMARY, LEFT], *saved)[0] == expected


def test_small_screen_after_disconnect():
    area = Rect(0, 25, 780, 510)
    assert fit_window([area], -1510, -65, 1400, 900) == (area, area)


@pytest.mark.parametrize("state", [dict(minimized=True), dict(visible=False), dict(full_screen=True)])
def test_transient_bounds_are_not_saved(state):
    config = Mock()
    save_window_state(ft.Window(left=-32000, top=-32000, **state), config)
    config.save_config.assert_not_called()
