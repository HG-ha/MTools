# -*- coding: utf-8 -*-
"""局域网双向快传与共享剪贴板视图模块。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    workspace_switch,
    ResizableSplitRow,
    WorkspacePreviewPanel,
    empty_state_box,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.lan_transfer_service import LanTransferService
from utils.file_utils import get_directory_path, pick_files


class LanTransferView(ft.Container):
    """电脑 ⇄ 手机扫码双向文件互传（支持大文件分块流式上传下载）与共享文本剪贴板。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        default_recv = (
            Path(config_service.get_output_dir()) / "lan_transfer"
            if config_service
            else Path.cwd() / "lan_transfer"
        )
        self.service = LanTransferService(default_receive_dir=default_recv)
        self.service.on_event = self._on_server_event

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "局域网快传",
            "手机扫码双向互传大文件/相册照片与共享文本剪贴板，支持一次性 PIN 码防蹭网",
            self._on_back_click,
        )

        self.recv_dir_tf = workspace_text_field(
            label="手机上传文件保存目录",
            value=str(self.service.receive_dir),
            expand=True,
            dense=True,
        )
        self.port_tf = workspace_text_field(label="端口 (0=随机)", value="0", width=115, dense=True)
        self.pin_sw = workspace_switch(label="PIN 码保护", value=True)
        self.start_btn = ft.FilledButton("启动快传", icon=ft.Icons.WIFI_TETHERING, on_click=self._on_start)
        self.stop_btn = ft.OutlinedButton("停止", icon=ft.Icons.STOP, disabled=True, on_click=self._on_stop)
        self.badges_row = ft.Row(spacing=6, run_spacing=6, wrap=True)

        dir_row = ft.Row(
            controls=[
                self.recv_dir_tf,
                ft.OutlinedButton("选择目录", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_recv_dir),
                ft.IconButton(icon=ft.Icons.OPEN_IN_NEW, tooltip="在访达/资源管理器中打开保存目录", on_click=self._on_open_recv_dir),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        ctrl_row = ft.Row(
            controls=[
                self.port_tf,
                self.pin_sw,
                self.start_btn,
                self.stop_btn,
                ft.OutlinedButton("复制链接", icon=ft.Icons.COPY, on_click=self._on_copy_url),
                self.badges_row,
            ],
            spacing=PADDING_SMALL,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # --- 左侧双模式面板 ---
        tab_bar, self._set_tab = segmented_tabs(
            [
                ("files", "双向文件互传", ft.Icons.SWAP_VERT),
                ("clip", "共享文本剪贴板", ft.Icons.CONTENT_PASTE),
            ],
            "files",
            self._on_tab_change,
        )

        self.shared_col = ft.Column(spacing=4, expand=True)
        self.received_col = ft.Column(spacing=4, expand=True)

        shared_card = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Text("待发文件", size=12, weight=ft.FontWeight.W_600, no_wrap=True, expand=True),
                            ft.IconButton(icon=ft.Icons.ADD_CIRCLE_OUTLINE, icon_size=17, visual_density=ft.VisualDensity.COMPACT, tooltip="添加待发文件", on_click=self._on_pick_shared_files),
                            ft.IconButton(icon=ft.Icons.DELETE_SWEEP_OUTLINED, icon_size=17, visual_density=ft.VisualDensity.COMPACT, tooltip="清空待发文件", on_click=self._on_clear_shared),
                        ],
                        spacing=2,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.shared_col,
                ],
                expand=True,
                spacing=6,
            ),
            expand=1,
        )

        received_card = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Text("已收文件", size=12, weight=ft.FontWeight.W_600, no_wrap=True, expand=True),
                            ft.IconButton(icon=ft.Icons.REFRESH, icon_size=17, visual_density=ft.VisualDensity.COMPACT, tooltip="刷新列表", on_click=lambda _: self._refresh_ui()),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.received_col,
                ],
                expand=True,
                spacing=6,
            ),
            expand=1,
        )

        self.files_section = ResizableSplitRow(
                                 shared_card,
                                 received_card,
                                 page=self._page,
                                 initial_ratio=0.50,
                             )

        self.clip_tf = workspace_text_field(
            label="共享文本（电脑推送后手机端一键读取；手机端发送的文字也会同步显示在此）",
            value="",
            multiline=True,
            expand=True,
        )
        self.clip_section = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.FilledButton("推送到手机端", icon=ft.Icons.SEND, on_click=self._on_push_clip),
                            ft.OutlinedButton("复制当前文本", icon=ft.Icons.COPY, on_click=lambda _: self._page.run_task(self._copy_text, self.clip_tf.value or "")),
                        ],
                        spacing=8,
                    ),
                    self.clip_tf,
                ],
                expand=True,
                spacing=8,
            ),
            expand=True,
            visible=False,
        )

        self.add_shared_top_btn = ft.OutlinedButton("添加待发文件", icon=ft.Icons.ADD, on_click=self._on_pick_shared_files)
        left_col = ft.Column(
            controls=[
                ft.Row([tab_bar, self.add_shared_top_btn], spacing=8, run_spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.files_section,
                self.clip_section,
            ],
            expand=True,
            spacing=8,
        )

        # --- 右侧扫码面板 ---
        self.qr_panel = WorkspacePreviewPanel(
            "手机扫码即连",
            empty_icon=ft.Icons.QR_CODE_2,
            empty_title="快传服务未启动",
            empty_hint="点击上方「启动快传」，同一 Wi-Fi 下手机相机扫码即可免装 App 双向传文件",
            width=255,
        )

        self.content = ft.Column(
            controls=[
                header,
                dir_row,
                ctrl_row,
                ResizableSplitRow(
                    left_col,
                    self.qr_panel,
                    page=self._page,
                    initial_ratio=0.68,
                ),
            ],
            expand=True,
            spacing=10,
        )

        self._refresh_ui(update=False)

    # ── 事件同步与 UI 渲染 ──

    def _on_server_event(self) -> None:
        page = self._page
        if page is not None and hasattr(page, "run_task") and type(page).__name__ != "MagicMock":
            try:
                page.run_task(self._sync_from_bg_async)
            except Exception:
                pass
            return

    async def _sync_from_bg_async(self) -> None:
        self._refresh_ui(update=True)

    def _refresh_ui(self, update: bool = True) -> None:
        snap = self.service.get_snapshot()

        # 状态胶囊
        self.badges_row.controls.clear()
        if snap["running"]:
            self.badges_row.controls.append(status_pill(f"运行中 · {snap['lan_url']}", tone="ok"))
            if snap["pin_code"]:
                self.badges_row.controls.append(status_pill(f"PIN: {snap['pin_code']}", tone="info"))
        else:
            self.badges_row.controls.append(status_pill("未启动", tone="neutral"))

        # 待发文件列表
        self.shared_col.controls.clear()
        if not snap["shared_files"]:
            self.shared_col.scroll = None
            self.shared_col.controls.append(
                empty_state_box(ft.Icons.UPLOAD_FILE_OUTLINED, "暂无待发文件", "拖入文件或点击右上角「添加文件」")
            )
        else:
            self.shared_col.scroll = ft.ScrollMode.AUTO
            for f in snap["shared_files"]:
                self.shared_col.controls.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                        border_radius=6,
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE)),
                        content=ft.Row(
                            [
                                ft.Column(
                                    [
                                        ft.Text(f["name"], size=12, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                        ft.Text(f["size_human"], size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ],
                                    spacing=1,
                                    expand=True,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.CLOSE,
                                    icon_size=15,
                                    tooltip="移除共享",
                                    on_click=lambda _, fid=f["id"]: self.service.remove_shared_file(fid),
                                ),
                            ],
                            spacing=4,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

        # 已接收文件列表
        self.received_col.controls.clear()
        if not snap["received_files"]:
            self.received_col.scroll = None
            self.received_col.controls.append(
                empty_state_box(ft.Icons.PHONE_IPHONE_OUTLINED, "等待手机上传", "手机扫码打开网页即可批量上传相册照片或文件")
            )
        else:
            self.received_col.scroll = ft.ScrollMode.AUTO
            for f in snap["received_files"]:
                self.received_col.controls.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                        border_radius=6,
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE)),
                        content=ft.Row(
                            [
                                ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE, size=15, color=ft.Colors.GREEN),
                                ft.Column(
                                    [
                                        ft.Text(f["name"], size=12, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                        ft.Text(f"{f['size_human']} · {f['received_at']}", size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ],
                                    spacing=1,
                                    expand=True,
                                ),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

        if snap["clipboard"] != (self.clip_tf.value or "") and snap["clipboard"]:
            self.clip_tf.value = snap["clipboard"]

        if update:
            self._safe_update()

    # ── 交互操作 ──

    def _on_tab_change(self, tab: str) -> None:
        if hasattr(self, "_set_tab"):
            self._set_tab(tab)
        self.files_section.visible = tab == "files"
        self.clip_section.visible = tab == "clip"
        self.add_shared_top_btn.visible = tab == "files"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        added = self.service.add_shared_files([Path(f) for f in files])
        if added:
            self._snack(f"已添加 {added} 个待发文件")

    async def _on_pick_shared_files(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择要发送给手机的文件", allow_multiple=True)
        if picked:
            paths = [
                Path(it["path"] if isinstance(it, dict) else it.path)
                for it in picked
                if (it.get("path") if isinstance(it, dict) else getattr(it, "path", None))
            ]
            if paths:
                self.add_files(paths)

    def _on_clear_shared(self, e=None) -> None:
        self.service.clear_shared_files()

    async def _on_pick_recv_dir(self, e=None) -> None:
        d = await get_directory_path(self._page, dialog_title="选择手机上传文件的保存目录")
        if d:
            self.recv_dir_tf.value = d
            resolved = Path(d).expanduser().resolve()
            resolved.mkdir(parents=True, exist_ok=True)
            with self.service._lock:
                self.service.receive_dir = resolved
            self._safe_update()

    def _on_open_recv_dir(self, e=None) -> None:
        target = Path((self.recv_dir_tf.value or "").strip() or self.service.receive_dir)
        target.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            elif os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except Exception as exc:
            self._snack(f"打开目录失败: {exc}")

    def _on_start(self, e=None) -> None:
        raw_dir = (self.recv_dir_tf.value or "").strip()
        if not raw_dir:
            self._snack("请先设置保存目录")
            return
        try:
            port = int((self.port_tf.value or "0").strip() or "0")
            snap = self.service.start(
                receive_dir=Path(raw_dir),
                port=port,
                require_pin=bool(self.pin_sw.value),
            )
            qr_png = LanTransferService.build_qr_png_bytes(snap["qr_url"])
            meta_lbl = f"PIN {snap['pin_code']}" if snap["pin_code"] else "免密直连"
            self.qr_panel.set_image(qr_png, meta=meta_lbl)
            self.start_btn.disabled = True
            self.stop_btn.disabled = False
            self._refresh_ui(update=True)
        except Exception as exc:
            self._snack(f"启动快传失败: {exc}")

    def _on_stop(self, e=None) -> None:
        self.service.stop()
        self.qr_panel.clear()
        self.start_btn.disabled = False
        self.stop_btn.disabled = True
        self._refresh_ui(update=True)

    def _on_push_clip(self, e=None) -> None:
        self.service.set_clipboard(self.clip_tf.value or "")
        self._snack("已更新共享剪贴板，手机端点击「从电脑拉取」即可获取")

    async def _on_copy_url(self, e=None) -> None:
        snap = self.service.get_snapshot()
        if not snap["running"]:
            self._snack("请先点击「启动快传」")
            return
        await self._copy_text(snap["qr_url"])

    async def _copy_text(self, text: str) -> None:
        if text:
            await ft.Clipboard().set(text)
            self._snack("已复制到剪贴板")

    def _snack(self, msg: str) -> None:
        try:
            self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=2200))
        except Exception:
            pass

    def get_keepalive_status(self) -> dict:
        running = bool(getattr(self.service, "is_running", False))
        port = getattr(self.service, "port", None)
        return {
            "active": running,
            "status": "running" if running else "idle",
            "detail": f"快传服务 :{port}" if running and port else ("快传服务运行中" if running else ""),
        }

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.service.on_event = None
        self.service.stop()
        self.on_back = None
        self.content = None
