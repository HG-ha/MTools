# -*- coding: utf-8 -*-
"""标题栏「正在活动的工具」悬浮管理面板。"""

from __future__ import annotations

from typing import Any, List, Optional

import flet as ft

from components.surface import SurfaceContainer, normalized_opacity
from components.workspace_ui import workspace_dialog
from constants.app_config import DEFAULT_COMPONENT_OPACITIES
from services.active_tools_service import ActiveToolInfo, ActiveToolsManager
from utils.lifecycle import is_control_mounted


def _status_accent(status: str) -> str:
    if status == "running":
        return ft.Colors.GREEN
    if status == "done":
        return ft.Colors.PRIMARY
    return ft.Colors.SECONDARY


def close_active_tools_panel(page: Any) -> None:
    """关闭已打开的活动工具悬浮面板并注销实时监听器。"""
    if page is None:
        return
    overlay_ctrl = getattr(page, "_active_tools_overlay", None)
    listener = getattr(page, "_active_tools_panel_listener", None)
    if listener is not None:
        try:
            ActiveToolsManager.instance().remove_listener(listener)
        except Exception:
            pass
        page._active_tools_panel_listener = None

    overlay = getattr(page, "overlay", None)
    if overlay_ctrl is not None and isinstance(overlay, list) and overlay_ctrl in overlay:
        overlay.remove(overlay_ctrl)
    page._active_tools_overlay = None
    try:
        page.update()
    except Exception:
        pass


def toggle_active_tools_panel(page: Any) -> None:
    """打开或关闭标题栏右上角的活动工具管理面板。"""
    if page is None:
        return

    existing = getattr(page, "_active_tools_overlay", None)
    if isinstance(existing, ft.Control):
        close_active_tools_panel(page)
        return

    mgr = ActiveToolsManager.instance()
    list_col = ft.Column(spacing=8, tight=True, scroll=ft.ScrollMode.AUTO)
    header_count = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

    def _resolve_surface_opacity(role_key: str) -> float:
        default_val = DEFAULT_COMPONENT_OPACITIES[role_key]
        cfg = getattr(page, "_surface_config", None)
        if cfg is None:
            mv = getattr(page, "_main_view", None) or getattr(page, "_main_view_instance", None)
            cfg = getattr(mv, "config_service", None) if mv is not None else None
        if cfg is not None and hasattr(cfg, "get_config_value"):
            return normalized_opacity(cfg.get_config_value(role_key, default_val), default_val)
        return default_val

    def _confirm_or_release(info: ActiveToolInfo) -> None:
        if not info.is_busy:
            mgr.release(info.tool_id)
            return

        def _do_stop(_=None) -> None:
            from utils.lifecycle import close_dialog
            close_dialog(page, dlg)
            mgr.release(info.tool_id)

        def _cancel(_=None) -> None:
            from utils.lifecycle import close_dialog
            close_dialog(page, dlg)

        dlg = workspace_dialog(
            page,
            title=f"停止并释放「{info.name}」",
            icon=ft.Icons.STOP_CIRCLE_OUTLINED,
            width=430,
            content=ft.Text(
                "该工具当前仍在后台运行任务或服务，确认停止后将中断当前操作并释放占用的内存与端口。",
                size=12.5,
            ),
            actions=[
                ft.TextButton("取消", on_click=_cancel),
                ft.FilledButton(
                    "停止并释放",
                    icon=ft.Icons.STOP_CIRCLE_OUTLINED,
                    style=ft.ButtonStyle(bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR),
                    on_click=_do_stop,
                ),
            ],
            on_close=_cancel,
        )
        try:
            page.show_dialog(dlg)
        except Exception:
            mgr.release(info.tool_id)

    def _build_item_row(info: ActiveToolInfo) -> ft.Control:
        accent = _status_accent(info.status)
        icon_name = getattr(ft.Icons, info.icon, ft.Icons.EXTENSION)

        badge = ft.Container(
            content=ft.Text(info.badge_text, size=10, weight=ft.FontWeight.W_600, color=accent),
            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
            border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.14, accent),
        )

        meta_controls: List[ft.Control] = [
            ft.Row(
                controls=[
                    ft.Text(
                        info.name,
                        size=13,
                        weight=ft.FontWeight.W_600,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        expand=True,
                    ),
                    badge,
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ft.Text(
                f"{info.category} · {info.detail}".strip(" ·") if info.detail else (info.category or "后台工具"),
                size=11,
                color=ft.Colors.ON_SURFACE_VARIANT,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
        ]
        if info.progress is not None and info.status == "running":
            meta_controls.append(
                ft.ProgressBar(value=info.progress, height=3, border_radius=2)
            )

        action_btns: List[ft.Control] = [
            ft.TextButton(
                "进入",
                on_click=lambda _, tid=info.tool_id: (
                    close_active_tools_panel(page),
                    mgr.open(tid),
                ),
                style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=4)),
            )
        ]
        if info.can_release:
            action_btns.append(
                ft.IconButton(
                    icon=ft.Icons.STOP_CIRCLE_OUTLINED if info.is_busy else ft.Icons.CLOSE_ROUNDED,
                    icon_size=17,
                    icon_color=ft.Colors.ERROR if info.is_busy else ft.Colors.ON_SURFACE_VARIANT,
                    tooltip="停止并释放" if info.is_busy else "释放后台常驻",
                    on_click=lambda _, item=info: _confirm_or_release(item),
                    style=ft.ButtonStyle(padding=4),
                )
            )

        item_card = SurfaceContainer(
            content=ft.Row(
                controls=[
                    ft.Container(
                        content=ft.Icon(icon_name, size=18, color=accent),
                        width=32,
                        height=32,
                        border_radius=8,
                        bgcolor=ft.Colors.with_opacity(0.12, accent),
                        alignment=ft.Alignment.CENTER,
                    ),
                    ft.Column(controls=meta_controls, spacing=3, expand=True, tight=True),
                    ft.Row(controls=action_btns, spacing=2, tight=True),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            surface_role="card",
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            border_radius=10,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        )
        item_card.apply_background_opacity(_resolve_surface_opacity("card_background_opacity"))
        return item_card

    def _render_snapshot(snap: List[ActiveToolInfo], *, do_update: bool = True) -> None:
        header_count.value = f"共 {len(snap)} 项" if snap else "空闲"
        if not snap:
            list_col.controls = [
                ft.Container(
                    content=ft.Column(
                        controls=[
                            ft.Icon(ft.Icons.LAYERS_CLEAR_OUTLINED, size=28, color=ft.Colors.OUTLINE),
                            ft.Text("当前没有运行中或后台常驻的工具", size=13, weight=ft.FontWeight.W_500),
                            ft.Text(
                                "耗时任务、本地服务或右键「退出后保持后台运行」的工具会在此集中展示。",
                                size=11,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                text_align=ft.TextAlign.CENTER,
                            ),
                        ],
                        spacing=6,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=12, vertical=24),
                    alignment=ft.Alignment.CENTER,
                )
            ]
        else:
            list_col.controls = [_build_item_row(item) for item in snap]

        if do_update and is_control_mounted(list_col):
            try:
                panel_card.update()
            except Exception:
                pass

    panel_opacity = _resolve_surface_opacity("panel_background_opacity")
    panel_card = SurfaceContainer(
        content=ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.LAYERS_ROUNDED, size=18, color=ft.Colors.PRIMARY),
                        ft.Text("正在活动的工具", size=14, weight=ft.FontWeight.W_600, expand=True),
                        header_count,
                        ft.IconButton(
                            icon=ft.Icons.CLOSE_ROUNDED,
                            icon_size=16,
                            tooltip="关闭",
                            on_click=lambda _: close_active_tools_panel(page),
                            style=ft.ButtonStyle(padding=4),
                        ),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Divider(height=1, thickness=0.6),
                ft.Container(
                    content=list_col,
                    height=None,
                    padding=ft.Padding.only(top=4),
                ),
            ],
            spacing=8,
            tight=True,
        ),
        surface_role="panel",
        width=380,
        padding=14,
        border_radius=14,
        bgcolor=ft.Colors.SURFACE_CONTAINER,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        blur=ft.Blur(16, 16, ft.BlurTileMode.CLAMP) if panel_opacity < 0.99 else None,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        shadow=ft.BoxShadow(
            spread_radius=0,
            blur_radius=16,
            color=ft.Colors.with_opacity(0.22, ft.Colors.BLACK),
            offset=ft.Offset(0, 6),
        ),
    )
    panel_card.apply_background_opacity(panel_opacity)

    # 限制滚动高度以防工具过多超出窗口
    panel_card.content.controls[2].constraints = ft.BoxConstraints(max_height=420)

    overlay_stack = ft.Stack(
        controls=[
            ft.GestureDetector(
                content=ft.Container(expand=True, bgcolor=ft.Colors.TRANSPARENT),
                on_tap=lambda _: close_active_tools_panel(page),
                on_secondary_tap=lambda _: close_active_tools_panel(page),
            ),
            ft.Container(
                content=panel_card,
                top=46,
                right=16,
            ),
        ],
        expand=True,
    )

    _render_snapshot(mgr.snapshot(), do_update=False)

    def _on_update(snap: List[ActiveToolInfo]) -> None:
        if hasattr(page, "run_task") and type(page).__name__ != "MagicMock":
            async def _render_async() -> None:
                _render_snapshot(snap, do_update=True)
            try:
                page.run_task(_render_async)
                return
            except Exception:
                pass
        _render_snapshot(snap, do_update=True)

    page._active_tools_overlay = overlay_stack
    page._active_tools_panel_listener = _on_update
    mgr.add_listener(_on_update)

    overlay = getattr(page, "overlay", None)
    if isinstance(overlay, list):
        overlay.append(overlay_stack)
    try:
        page.update()
    except Exception:
        pass
