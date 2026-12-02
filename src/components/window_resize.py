"""Restore the top resize handles hidden by a custom desktop title bar."""

import flet as ft


class TopResizeArea(ft.Row):
    """A narrow overlay; the rest of the title bar remains draggable/clickable."""

    def __init__(self, page):
        self._window = page.window
        handles = []
        for edge, cursor, width in (
            (ft.WindowResizeEdge.TOP_LEFT, ft.MouseCursor.RESIZE_UP_LEFT, 12),
            (ft.WindowResizeEdge.TOP, ft.MouseCursor.RESIZE_UP_DOWN, None),
            (ft.WindowResizeEdge.TOP_RIGHT, ft.MouseCursor.RESIZE_UP_RIGHT, 12),
        ):
            async def resize(event, edge=edge):
                if self.can_resize():
                    await self._window.start_resizing(edge)

            handles.append(ft.GestureDetector(
                content=ft.Container(bgcolor=ft.Colors.TRANSPARENT),
                on_pan_start=resize,
                mouse_cursor=cursor,
                width=width,
                expand=width is None,
            ))
        super().__init__(handles, spacing=0, height=6, top=0, left=0, right=0,
                         vertical_alignment=ft.CrossAxisAlignment.STRETCH)

    def can_resize(self):
        return self._window.resizable and not (
            self._window.maximized or self._window.full_screen)

    def before_update(self):
        super().before_update()
        self.visible = self.can_resize()
