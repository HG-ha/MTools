"""Background-only opacity for the app's reusable component surfaces."""

import math
import unicodedata

import flet as ft
from constants.app_config import DEFAULT_COMPONENT_OPACITIES


# Keep foregrounds and focus outlines crisp while letting surfaces obey custom opacity.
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


_DROPDOWN_OPTION_STYLE = ft.ButtonStyle(
    padding=ft.Padding.symmetric(horizontal=10, vertical=2),
    shape=ft.RoundedRectangleBorder(radius=6),
    text_style=ft.TextStyle(size=12.5),
    visual_density=ft.VisualDensity.COMPACT,
)


class SurfaceDropdown(_SurfaceOpacity, ft.Dropdown):
    _surface_role = "input"
    _surface_attributes = ("fill_color",)

    def __init__(self, *args, **kwargs):
        self._explicit_menu_width = kwargs.get("menu_width") is not None
        self._explicit_menu_height = kwargs.get("menu_height") is not None
        self._fixed_width = bool(kwargs.pop("fixed_width", False))
        if isinstance(kwargs.get("width"), (int, float)) and 0 < kwargs["width"] < 92:
            kwargs["width"] = 92
        super().__init__(*args, **kwargs)
        self._apply_comfortable_menu_metrics()

    def _apply_comfortable_menu_metrics(self) -> None:
        opts = list(self.options or [])
        max_units = 0
        for opt in opts:
            if getattr(opt, "style", None) is None:
                opt.style = _DROPDOWN_OPTION_STYLE
            raw_label = opt.text if getattr(opt, "text", None) is not None else (getattr(opt, "key", None) or "")
            units = sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in str(raw_label))
            if units > max_units:
                max_units = units

        lbl_raw = getattr(self, "label", None)
        lbl_units = (
            sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in str(lbl_raw))
            if isinstance(lbl_raw, str) and lbl_raw
            else 0
        )

        if isinstance(self.width, (int, float)) and self.width > 0:
            # 闭合态含左右内边距与右侧下拉箭头按钮，按东亚宽字符实测统一推导最小不截断宽度
            if not self._fixed_width and (max_units > 0 or lbl_units > 0):
                eff_units = max(min(max_units, 28), lbl_units)
                min_box_w = min(300, max(92, int(eff_units * 7.5 + 72)))
                if float(self.width) < float(min_box_w):
                    self.width = float(min_box_w)

            if not self._explicit_menu_width:
                comfortable_w = min(400, max(136, int(max_units * 7.5 + 48)))
                self.menu_width = max(float(self.width), float(comfortable_w))

        # Flutter DropdownMenu 的 menuHeight 为固定高度而非最大高度：
        # 选项较少时不设 menu_height 以紧密贴合内容（消除底部大片空白），仅在长列表（> 8 项）时限制滚动高度。
        if not self._explicit_menu_height:
            self.menu_height = 300 if len(opts) > 8 else None

    def apply_background_opacity(self, opacity):
        super().apply_background_opacity(opacity)
        ms = getattr(self, "menu_style", None)
        if ms is not None:
            sources = getattr(self, "_surface_sources", {})
            cur_bg = getattr(ms, "bgcolor", None)
            src_bg, applied_bg = sources.get("__menu_bgcolor__", (cur_bg, cur_bg))
            if cur_bg != applied_bg:
                src_bg = cur_bg
            resolved_bg = background_color(src_bg, opacity)
            sources["__menu_bgcolor__"] = (src_bg, resolved_bg)
            self._surface_sources = sources
            new_elev = 0 if opacity < 0.85 else 6
            new_shadow = ft.Colors.TRANSPARENT if opacity < 0.85 else None
            if cur_bg != resolved_bg or getattr(ms, "elevation", None) != new_elev:
                self.menu_style = ft.MenuStyle(
                    alignment=ms.alignment,
                    bgcolor=resolved_bg,
                    shadow_color=new_shadow,
                    elevation=new_elev,
                    padding=ms.padding,
                    side=ms.side or ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT),
                    shape=ms.shape or ft.RoundedRectangleBorder(radius=8),
                    mouse_cursor=ms.mouse_cursor,
                    fixed_size=ms.fixed_size,
                    max_size=ms.max_size,
                    min_size=ms.min_size,
                    visual_density=ms.visual_density,
                )

    def before_update(self):
        self._apply_comfortable_menu_metrics()
        super().before_update()
