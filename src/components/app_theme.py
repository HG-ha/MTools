"""Layered neutral surfaces for the light and dark desktop themes."""

import sys
from typing import Any, Optional

import flet as ft

from components.surface import COMPONENT_SURFACES, background_color, normalized_opacity
from constants.app_config import DEFAULT_COMPONENT_OPACITIES, PRIMARY_COLOR


def resolve_theme_opacities(
    config_service: Any = None,
    opacities: Optional[dict[str, float]] = None,
) -> dict[str, float]:
    """解析组件背景不透明度配置（card / panel / input）。"""
    resolved: dict[str, float] = {}
    raw_map = opacities or {}
    for role, (cfg_key, _label) in COMPONENT_SURFACES.items():
        default = DEFAULT_COMPONENT_OPACITIES[cfg_key]
        if role in raw_map:
            val = raw_map[role]
        elif cfg_key in raw_map:
            val = raw_map[cfg_key]
        elif config_service is not None and hasattr(config_service, "get_config_value"):
            val = config_service.get_config_value(cfg_key, default)
        else:
            val = default
        resolved[role] = normalized_opacity(val, default)
    return resolved


def resolve_effective_font_family(font_family: Optional[str]) -> Optional[str]:
    """将配置中的 'System' 占位字体解析为各平台高清矢量 UI 字体。

    注意：Windows 系统中存在名为 'System' 的传统 8x16 点阵位图字体（vgasys.fon），
    若直接将 'System' 传给 Flutter ThemeData(fontFamily: 'System')，在高分屏 125%/150%/200%
    分数缩放下会触发位图字体拉伸或未抗锯齿的 SimSun 回退，导致整个界面字体发虚模糊。
    """
    if not font_family or font_family == "System":
        if sys.platform == "win32":
            return "Microsoft YaHei UI"
        return None
    return font_family


def build_app_theme(
    accent: str,
    font_family: Optional[str],
    dark: bool = False,
    opacities: Optional[dict[str, float]] = None,
) -> ft.Theme:
    eff_font = resolve_effective_font_family(font_family)
    ops = resolve_theme_opacities(opacities=opacities)
    panel_op = ops["panel"]
    input_op = ops["input"]

    # Keep subtle warm/cool differences between surfaces without tinting the
    # entire workspace with the selected accent colour.
    if dark:
        palette = dict(
            surface="#141619", surface_dim="#101214", surface_bright="#34373B",
            surface_container_lowest="#101215", surface_container_low="#1B1E21",
            surface_container="#222529", surface_container_high="#2A2D31",
            surface_container_highest="#34363A", on_surface="#E4E3DF",
            on_surface_variant="#C0C2C1", outline="#909491", outline_variant="#454A49",
        )
        dialog_base = "#1C2026"
    else:
        palette = dict(
            surface="#F8F8F6", surface_dim="#DFE1DD", surface_bright="#FFFFFF",
            surface_container_lowest="#FFFFFF", surface_container_low="#F2F3F0",
            surface_container="#EAEBE8", surface_container_high="#E3E5E1",
            surface_container_highest="#DBDEDA", on_surface="#1B1F1E",
            on_surface_variant="#454D49", outline="#747C77", outline_variant="#C5CBC6",
        )
        dialog_base = "#FFFFFF"

    compact = ft.ButtonStyle(
        shape=ft.RoundedRectangleBorder(radius=7),
        padding=ft.Padding.symmetric(horizontal=13, vertical=7),
        text_style=ft.TextStyle(size=12.5, weight=ft.FontWeight.W_600, font_family=eff_font),
        icon_size=16,
        overlay_color=ft.Colors.with_opacity(0.10, ft.Colors.ON_PRIMARY),
        visual_density=ft.VisualDensity.COMFORTABLE,
    )
    menu_bg = background_color(palette["surface_container_high"], input_op)
    menu_elev = 0 if input_op < 0.85 else 6
    menu_shadow = ft.Colors.TRANSPARENT if input_op < 0.85 else None
    menu_surface = ft.MenuStyle(
        bgcolor=menu_bg,
        shadow_color=menu_shadow,
        shape=ft.RoundedRectangleBorder(radius=8),
        side=ft.BorderSide(1, palette["outline_variant"]),
        elevation=menu_elev,
        padding=ft.Padding.symmetric(horizontal=4, vertical=4),
        visual_density=ft.VisualDensity.COMPACT,
    )

    popup_bg = background_color(palette["surface_container_high"], panel_op)
    popup_elev = 0 if panel_op < 0.85 else 6
    popup_shadow = ft.Colors.TRANSPARENT if panel_op < 0.85 else None

    btn_default_bg = background_color(palette["surface_container_high"], input_op)
    btn_hover_bg = background_color(palette["surface_bright"], min(1.0, input_op + 0.14))
    btn_disabled_bg = background_color(palette["surface_container"], input_op * 0.5)
    secondary_btn_style = ft.ButtonStyle(
        color={
            ft.ControlState.DEFAULT: palette["on_surface"],
            ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, palette["on_surface"]),
        },
        bgcolor={
            ft.ControlState.DEFAULT: btn_default_bg,
            ft.ControlState.HOVERED: btn_hover_bg,
            ft.ControlState.DISABLED: btn_disabled_bg,
        },
        shadow_color=ft.Colors.TRANSPARENT,
        shape=ft.RoundedRectangleBorder(radius=7),
        padding=ft.Padding.symmetric(horizontal=13, vertical=7),
        text_style=ft.TextStyle(size=12.5, weight=ft.FontWeight.W_500, font_family=eff_font),
        icon_size=16,
        elevation=0,
        side=ft.BorderSide(1, palette["outline_variant"]),
        overlay_color=ft.Colors.with_opacity(0.08, palette["on_surface"]),
        visual_density=ft.VisualDensity.COMFORTABLE,
    )

    # 桌面级模态弹窗：保持可读性底线同时跟随自定义面板透明度，配 12px 圆角与 1px 清晰描边
    dialog_op = 1.0 if panel_op >= 0.99 else max(0.84, 0.84 + 0.16 * panel_op)
    dialog_bg = background_color(dialog_base, dialog_op)

    return ft.Theme(
        color_scheme_seed=accent,
        color_scheme=ft.ColorScheme(**palette),
        scaffold_bgcolor=palette["surface"],
        canvas_color=palette["surface"],
        font_family=eff_font,
        visual_density=ft.VisualDensity.COMPACT,
        dialog_theme=ft.DialogTheme(
            bgcolor=dialog_bg,
            elevation=8,
            shadow_color=ft.Colors.with_opacity(0.36, "#000000"),
            barrier_color=ft.Colors.with_opacity(0.54, "#000000"),
            shape=ft.RoundedRectangleBorder(
                radius=12,
                side=ft.BorderSide(1, palette["outline_variant"]),
            ),
            title_text_style=ft.TextStyle(
                size=15,
                weight=ft.FontWeight.W_600,
                color=palette["on_surface"],
                font_family=eff_font,
            ),
            content_text_style=ft.TextStyle(
                size=13,
                color=palette["on_surface"],
                font_family=eff_font,
            ),
            actions_padding=ft.Padding.only(left=18, right=18, top=8, bottom=14),
            inset_padding=ft.Padding.symmetric(horizontal=32, vertical=24),
        ),
        dropdown_theme=ft.DropdownTheme(
            text_style=ft.TextStyle(size=13, color=palette["on_surface"], font_family=eff_font),
            menu_style=menu_surface,
        ),
        popup_menu_theme=ft.PopupMenuTheme(
            color=popup_bg,
            shadow_color=popup_shadow,
            shape=ft.RoundedRectangleBorder(
                radius=10,
                side=ft.BorderSide(1, palette["outline_variant"]),
            ),
            elevation=popup_elev,
            icon_size=17,
            icon_color=palette["on_surface_variant"],
            label_text_style=ft.TextStyle(size=13, color=palette["on_surface"], font_family=eff_font),
            menu_padding=ft.Padding.symmetric(horizontal=6, vertical=6),
        ),
        navigation_rail_theme=ft.NavigationRailTheme(
            min_width=74,
            min_extended_width=176,
            selected_label_text_style=ft.TextStyle(
                size=11,
                weight=ft.FontWeight.W_600,
                color=palette["on_surface"],
                font_family=eff_font,
            ),
            unselected_label_text_style=ft.TextStyle(
                size=11,
                color=palette["on_surface_variant"],
                font_family=eff_font,
            ),
        ),
        icon_button_theme=ft.IconButtonTheme(style=ft.ButtonStyle(
            padding=5,
            icon_size=18,
            visual_density=ft.VisualDensity.COMPACT,
        )),
        button_theme=ft.ButtonTheme(style=secondary_btn_style),
        filled_button_theme=ft.FilledButtonTheme(style=compact),
        outlined_button_theme=ft.OutlinedButtonTheme(style=secondary_btn_style),
        text_button_theme=ft.TextButtonTheme(style=ft.ButtonStyle(
            color={ft.ControlState.DEFAULT: ft.Colors.ON_SURFACE_VARIANT,
                   ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, ft.Colors.ON_SURFACE)},
            shape=ft.RoundedRectangleBorder(radius=7),
            padding=ft.Padding.symmetric(horizontal=12, vertical=7),
            text_style=ft.TextStyle(size=12.5, font_family=eff_font),
            icon_size=16,
            visual_density=ft.VisualDensity.COMFORTABLE,
        )),
        radio_theme=ft.RadioTheme(
            visual_density=ft.VisualDensity.COMPACT,
            splash_radius=12,
        ),
        checkbox_theme=ft.CheckboxTheme(
            visual_density=ft.VisualDensity.COMPACT,
            splash_radius=12,
        ),
        switch_theme=ft.SwitchTheme(
            splash_radius=12,
            padding=ft.Padding.all(0),
        ),
    )


def apply_page_themes(
    page: Optional[ft.Page],
    config_service: Any = None,
    *,
    accent: Optional[str] = None,
    font_family: Optional[str] = None,
    opacities: Optional[dict[str, float]] = None,
) -> None:
    """根据当前主题色、字体与组件透明度统一重建并挂载浅色/深色 Theme。"""
    if page is None:
        return
    eff_accent = accent or (
        config_service.get_config_value("theme_color", PRIMARY_COLOR)
        if config_service is not None and hasattr(config_service, "get_config_value")
        else PRIMARY_COLOR
    )
    eff_font = font_family if font_family is not None else (
        config_service.get_config_value("font_family", "System")
        if config_service is not None and hasattr(config_service, "get_config_value")
        else "System"
    )
    ops = resolve_theme_opacities(config_service=config_service, opacities=opacities)
    page.theme = build_app_theme(eff_accent, eff_font, dark=False, opacities=ops)
    page.dark_theme = build_app_theme(eff_accent, eff_font, dark=True, opacities=ops)
