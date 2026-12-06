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
        shape=ft.RoundedRectangleBorder(radius=7),
        padding=ft.Padding.symmetric(horizontal=12, vertical=6),
        text_style=ft.TextStyle(size=12, weight=ft.FontWeight.W_600, font_family=font_family),
        overlay_color=ft.Colors.with_opacity(0.10, ft.Colors.ON_PRIMARY),
        visual_density=ft.VisualDensity.COMPACT,
    )
    menu_surface = ft.MenuStyle(
        bgcolor=palette["surface_container_high"],
        shape=ft.RoundedRectangleBorder(radius=10),
        side=ft.BorderSide(1, palette["outline_variant"]),
        elevation=6,
        padding=ft.Padding.symmetric(horizontal=8, vertical=8),
        visual_density=ft.VisualDensity.COMFORTABLE,
    )
    return ft.Theme(
        color_scheme_seed=accent,
        color_scheme=ft.ColorScheme(**palette),
        scaffold_bgcolor=palette["surface"],
        canvas_color=palette["surface"],
        font_family=font_family,
        visual_density=ft.VisualDensity.COMPACT,
        dropdown_theme=ft.DropdownTheme(
            text_style=ft.TextStyle(size=13, color=palette["on_surface"], font_family=font_family),
            menu_style=menu_surface,
        ),
        popup_menu_theme=ft.PopupMenuTheme(
            color=palette["surface_container_high"],
            shape=ft.RoundedRectangleBorder(radius=10),
            elevation=6,
            icon_size=17,
            icon_color=palette["on_surface_variant"],
            label_text_style=ft.TextStyle(size=13, color=palette["on_surface"], font_family=font_family),
            menu_padding=ft.Padding.symmetric(horizontal=6, vertical=8),
        ),
        navigation_rail_theme=ft.NavigationRailTheme(
            min_width=74,
            min_extended_width=176,
            selected_label_text_style=ft.TextStyle(
                size=11,
                weight=ft.FontWeight.W_600,
                color=palette["on_surface"],
                font_family=font_family,
            ),
            unselected_label_text_style=ft.TextStyle(
                size=11,
                color=palette["on_surface_variant"],
                font_family=font_family,
            ),
        ),
        icon_button_theme=ft.IconButtonTheme(style=ft.ButtonStyle(
            padding=5,
            icon_size=18,
            visual_density=ft.VisualDensity.COMPACT,
        )),
        button_theme=ft.ButtonTheme(style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=7),
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            text_style=ft.TextStyle(size=12, font_family=font_family),
            elevation=0,
            visual_density=ft.VisualDensity.COMPACT,
        )),
        filled_button_theme=ft.FilledButtonTheme(style=compact),
        outlined_button_theme=ft.OutlinedButtonTheme(style=ft.ButtonStyle(
            color={ft.ControlState.DEFAULT: ft.Colors.ON_SURFACE,
                   ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, ft.Colors.ON_SURFACE)},
            shape=ft.RoundedRectangleBorder(radius=7),
            bgcolor={ft.ControlState.DEFAULT: ft.Colors.SURFACE_CONTAINER_HIGH,
                     ft.ControlState.DISABLED: ft.Colors.SURFACE_CONTAINER},
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            text_style=ft.TextStyle(size=12, font_family=font_family),
            side=ft.BorderSide(0, ft.Colors.TRANSPARENT),
            overlay_color=ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE),
            visual_density=ft.VisualDensity.COMPACT,
        )),
        text_button_theme=ft.TextButtonTheme(style=ft.ButtonStyle(
            color={ft.ControlState.DEFAULT: ft.Colors.ON_SURFACE_VARIANT,
                   ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, ft.Colors.ON_SURFACE)},
            shape=ft.RoundedRectangleBorder(radius=7),
            padding=ft.Padding.symmetric(horizontal=8, vertical=5),
            text_style=ft.TextStyle(size=12, font_family=font_family),
            visual_density=ft.VisualDensity.COMPACT,
        )),
    )
