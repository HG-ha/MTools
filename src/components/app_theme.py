"""Layered neutral surfaces for the light and dark desktop themes."""

import flet as ft


def build_app_theme(accent: str, font_family: str, dark: bool = False) -> ft.Theme:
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
        shape=ft.RoundedRectangleBorder(radius=8),
        padding=ft.Padding.symmetric(horizontal=16, vertical=10),
        text_style=ft.TextStyle(weight=ft.FontWeight.W_600, font_family=font_family),
        overlay_color=ft.Colors.with_opacity(0.10, ft.Colors.ON_PRIMARY),
    )
    return ft.Theme(
        color_scheme_seed=accent,
        color_scheme=ft.ColorScheme(**palette),
        scaffold_bgcolor=palette["surface"],
        canvas_color=palette["surface"],
        font_family=font_family,
        button_theme=ft.ButtonTheme(style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=8),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            elevation=0,
        )),
        filled_button_theme=ft.FilledButtonTheme(style=compact),
        outlined_button_theme=ft.OutlinedButtonTheme(style=ft.ButtonStyle(
            color={ft.ControlState.DEFAULT: ft.Colors.ON_SURFACE,
                   ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, ft.Colors.ON_SURFACE)},
            shape=ft.RoundedRectangleBorder(radius=8),
            bgcolor={ft.ControlState.DEFAULT: ft.Colors.SURFACE_CONTAINER_HIGH,
                     ft.ControlState.DISABLED: ft.Colors.SURFACE_CONTAINER},
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            side=ft.BorderSide(0, ft.Colors.TRANSPARENT),
            overlay_color=ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE),
        )),
        text_button_theme=ft.TextButtonTheme(style=ft.ButtonStyle(
            color={ft.ControlState.DEFAULT: ft.Colors.ON_SURFACE_VARIANT,
                   ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, ft.Colors.ON_SURFACE)},
            shape=ft.RoundedRectangleBorder(radius=8),
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        )),
    )
