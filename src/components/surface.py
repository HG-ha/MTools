"""Background-only opacity for the app's reusable component surfaces."""

import math

import flet as ft
from constants.app_config import DEFAULT_COMPONENT_OPACITIES


# Keep foregrounds, focus outlines, popup menus and image pixels opaque.
COMPONENT_SURFACES = {
    "card": ("card_background_opacity", "工具卡片"),
    "panel": ("panel_background_opacity", "工作面板"),
    "input": ("input_background_opacity", "输入框 / 下拉框"),
}


def normalized_opacity(value, default=1.0):
    """Accept old/imported configuration without sending invalid alpha to Flet."""
    try:
        value = float(value)
        return min(1.0, max(0.0, value)) if math.isfinite(value) else default
    except (TypeError, ValueError):
        return default


def background_color(color, opacity):
    if color is None or opacity == 1:
        return color
    # A caller may supply an already translucent surface. Multiply once, rather
    # than repeatedly attenuating it on every hover or page update.
    base, separator, alpha = (color.value if isinstance(color, ft.Colors) else str(color)).partition(",")
    if separator:
        opacity *= normalized_opacity(alpha)
    return ft.Colors.with_opacity(round(opacity, 4), base)


class _SurfaceOpacity:
    _surface_role = "panel"
    _surface_attributes = ("bgcolor",)

    def before_update(self):
        super().before_update()
        try:
            config = getattr(self.page, "_surface_config", None)
        except RuntimeError:  # Also allow constructing controls off-page.
            config = None
        key = COMPONENT_SURFACES[self._surface_role][0]
        default = DEFAULT_COMPONENT_OPACITIES[key]
        opacity = normalized_opacity(config.get_config_value(key, default), default) if config else default
        self.apply_background_opacity(opacity)

    def apply_background_opacity(self, opacity):
        """Resolve from the original color, including colors changed by a view."""
        sources = getattr(self, "_surface_sources", {})
        for attribute in self._surface_attributes:
            current = getattr(self, attribute, None)
            source, applied = sources.get(attribute, (current, current))
            if current != applied:
                source = current
            resolved = background_color(source, opacity)
            if current != resolved:
                setattr(self, attribute, resolved)
            sources[attribute] = (source, resolved)
        self._surface_sources = sources


class SurfaceContainer(_SurfaceOpacity, ft.Container):
    def __init__(self, *args, surface_role="panel", **kwargs):
        super().__init__(*args, **kwargs)
        self._surface_role = surface_role


class SurfaceTextField(_SurfaceOpacity, ft.TextField):
    _surface_role = "input"
    _surface_attributes = ("fill_color", "hover_color")


class SurfaceDropdown(_SurfaceOpacity, ft.Dropdown):
    _surface_role = "input"
    _surface_attributes = ("fill_color",)
