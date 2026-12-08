"""Layered neutral surfaces for the light and dark desktop themes."""

import sys
from typing import Optional

import flet as ft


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


def build_app_theme(accent: str, font_family: Optional[str], dark: bool = False) -> ft.Theme:
    eff_font = resolve_effective_font_family(font_family)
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
    else:
        palette = dict(
            surface="#F8F8F6", surface_dim="#DFE1DD", surface_bright="#FFFFFF",
            surface_container_lowest="#FFFFFF", surface_container_low="#F2F3F0",
            surface_container="#EAEBE8", surface_container_high="#E3E5E1",
            surface_container_highest="#DBDEDA", on_surface="#1B1F1E",
            on_surface_variant="#454D49", outline="#747C77", outline_variant="#C5CBC6",
        )
    compact = ft.ButtonStyle(
        shape=ft.RoundedRectangleBorder(radius=7),
        padding=ft.Padding.symmetric(horizontal=13, vertical=7),
        text_style=ft.TextStyle(size=12.5, weight=ft.FontWeight.W_600, font_family=eff_font),
        icon_size=16,
        overlay_color=ft.Colors.with_opacity(0.10, ft.Colors.ON_PRIMARY),
        visual_density=ft.VisualDensity.COMFORTABLE,
    )
    menu_surface = ft.MenuStyle(
        bgcolor=palette["surface_container_high"],
        shape=ft.RoundedRectangleBorder(radius=8),
        side=ft.BorderSide(1, palette["outline_variant"]),
        elevation=6,
        padding=ft.Padding.symmetric(horizontal=4, vertical=4),
        visual_density=ft.VisualDensity.COMPACT,
    )
    return ft.Theme(
        color_scheme_seed=accent,
        color_scheme=ft.ColorScheme(**palette),
        scaffold_bgcolor=palette["surface"],
        canvas_color=palette["surface"],
        font_family=eff_font,
        visual_density=ft.VisualDensity.COMPACT,
        dropdown_theme=ft.DropdownTheme(
            text_style=ft.TextStyle(size=13, color=palette["on_surface"], font_family=eff_font),
            menu_style=menu_surface,
        ),
        popup_menu_theme=ft.PopupMenuTheme(
            color=palette["surface_container_high"],
            shape=ft.RoundedRectangleBorder(radius=10),
            elevation=6,
            icon_size=17,
            icon_color=palette["on_surface_variant"],
            label_text_style=ft.TextStyle(size=13, color=palette["on_surface"], font_family=eff_font),
            menu_padding=ft.Padding.symmetric(horizontal=6, vertical=8),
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
        button_theme=ft.ButtonTheme(style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=7),
            padding=ft.Padding.symmetric(horizontal=13, vertical=7),
            text_style=ft.TextStyle(size=12.5, font_family=eff_font),
            icon_size=16,
            elevation=0,
            visual_density=ft.VisualDensity.COMFORTABLE,
        )),
        filled_button_theme=ft.FilledButtonTheme(style=compact),
        outlined_button_theme=ft.OutlinedButtonTheme(style=ft.ButtonStyle(
            color={ft.ControlState.DEFAULT: ft.Colors.ON_SURFACE,
                   ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, ft.Colors.ON_SURFACE)},
            shape=ft.RoundedRectangleBorder(radius=7),
            bgcolor={ft.ControlState.DEFAULT: ft.Colors.SURFACE_CONTAINER_HIGH,
                     ft.ControlState.DISABLED: ft.Colors.SURFACE_CONTAINER},
            padding=ft.Padding.symmetric(horizontal=13, vertical=7),
            text_style=ft.TextStyle(size=12.5, font_family=eff_font),
            icon_size=16,
            side=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT),
            overlay_color=ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE),
            visual_density=ft.VisualDensity.COMFORTABLE,
        )),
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
