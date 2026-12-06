"""Compact external-tool inventory with upstream update checking and GPU backend selection."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys

import flet as ft

from components.workspace_ui import status_pill, workspace_dropdown
from services.extension_store import AI_ENGINE_KEYS, EXTENSIONS, get_extension_store
from services.model_store import ACTIVE_DOWNLOAD_STATES


class ExtensionManager(ft.Container):
    def __init__(self, page, config, focus=None):
        super().__init__(expand=True)
        self._page = page
        self._config = config
        self.focus = focus
        self.inventory = {}
        self._alive = False
        self._checking_updates = False
        self._signature = None
        self._terminal = None

        self.summary = ft.Text('正在检测扩展…', size=13)
        self.message = ft.Text(size=12, color=ft.Colors.ERROR, visible=False)
        self.rows = ft.ListView(expand=True, spacing=0)
        self.install_missing = ft.TextButton('安装缺失扩展', icon=ft.Icons.DOWNLOAD, on_click=self._install_missing)
        self.check_updates_btn = ft.TextButton(
            '检查更新',
            icon=ft.Icons.SYSTEM_UPDATE_ALT,
            on_click=self._check_updates,
        )
        self.root_path_text = ft.Text(
            f'扩展目录：{self.store.root}',
            size=11,
            selectable=True,
            expand=True,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.content = ft.Column([
            ft.Row([
                self.summary,
                self.check_updates_btn,
                self.install_missing,
                ft.TextButton('取消安装', on_click=self._cancel_all),
                ft.IconButton(ft.Icons.REFRESH, tooltip='重新检测', on_click=self._refresh),
            ], spacing=4, wrap=True),
            self.message,
            self.rows,
            ft.Row([
                self.root_path_text,
                ft.IconButton(ft.Icons.FOLDER_OPEN, tooltip='打开扩展目录', on_click=self._open_folder),
            ], spacing=8),
            ft.Text(
                '跟随设置中的数据存储位置。支持 llama.cpp / stable-diffusion.cpp 官方版本自动检测与一键热更新。',
                size=11,
                color=ft.Colors.ON_SURFACE_VARIANT,
            ),
        ], spacing=8, expand=True)
        self.render()

    @property
    def store(self):
        return get_extension_store(self._config)

    def did_mount(self):
        self._alive = True
        self._page.run_task(self._poll)
        self._page.run_task(self._auto_check_updates_once)

    def will_unmount(self):
        self._alive = False

    async def _auto_check_updates_once(self):
        try:
            self.inventory = await asyncio.to_thread(self.store.check_updates, force=False)
            self._signature = None
            if self._alive and self.render():
                self.update()
        except Exception:
            pass

    async def _scan(self):
        self.inventory = await asyncio.to_thread(self.store.scan)
        self._signature = None

    async def _poll(self):
        await self._scan()
        while self._alive:
            terminal = tuple((k, j.state) for k, j in self.store.jobs.copy().items())
            if self._terminal != terminal:
                self._terminal = terminal
                await self._scan()
            if self._alive and self.render():
                self.update()
            await asyncio.sleep(.3)

    def _on_backend_change(self, key: str, value: str) -> None:
        self.store.set_backend_preference(key, value)
        self._signature = None
        if self._alive and self.render():
            self.update()

    def render(self):
        self.root_path_text.value = f'扩展目录：{self.store.root}'
        jobs = self.store.jobs.copy()
        signature = (
            str(self.store.root),
            self._checking_updates,
            tuple((k, self.store.get_backend_preference(k)) for k in AI_ENGINE_KEYS),
            tuple(self.inventory.items()),
            tuple((key, job.state, round(job.progress, 3), job.message) for key, job in jobs.items()),
        )
        if signature == self._signature:
            return False
        self._signature = signature
        controls = []
        available = sum(info.state in {'installed', 'external'} for info in self.inventory.values())
        updatable = sum(1 for info in self.inventory.values() if getattr(info, 'update_available', False))
        self.summary.value = (
            f'可用 {available} 项 · 共 {len(EXTENSIONS)} 项'
            + (f' · {updatable} 项可更新' if updatable else '')
        )
        self.check_updates_btn.disabled = self._checking_updates
        self.check_updates_btn.content = '检查中…' if self._checking_updates else '检查更新'
        self.install_missing.disabled = not any(info.state in {'missing', 'broken'} for info in self.inventory.values())

        for key, spec in sorted(EXTENSIONS.items(), key=lambda item: item[0] != self.focus):
            info, job = self.inventory.get(key), jobs.get(key)
            active = job is not None and job.state in ACTIVE_DOWNLOAD_STATES
            state = {
                'installed': '可更新' if (info and info.update_available) else '已安装',
                'external': '外部工具',
                'missing': '未安装',
                'broken': '需要修复',
                'unsupported': '无需安装',
            }.get(info.state if info else '', '检测中…')

            title_row_items: list[ft.Control] = [ft.Text(spec.name, size=13, weight=ft.FontWeight.W_600)]
            if info and info.update_available and info.latest_tag:
                title_row_items.append(status_pill(f'新版 {info.latest_tag}', tone='info'))
            elif info and info.installed_tag:
                title_row_items.append(status_pill(info.installed_tag, tone='ok'))

            details: list[ft.Control] = [
                ft.Row(title_row_items, spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Text(spec.purpose, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ]
            if info:
                details.append(ft.Text(info.version or info.message, size=11,
                                       color=ft.Colors.ON_SURFACE_VARIANT, max_lines=2))
                if info.path:
                    details.append(ft.Text(info.path, size=11, selectable=True, max_lines=2,
                                           color=ft.Colors.ON_SURFACE_VARIANT))

            if spec.supports_backend_choice:
                bk_opts = self.store.backend_options(key)
                if len(bk_opts) > 1:
                    cur_bk = self.store.get_backend_preference(key)
                    details.append(
                        ft.Row(
                            [
                                ft.Text('硬件加速后端：', size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                workspace_dropdown(
                                    value=cur_bk,
                                    width=195,
                                    options=[ft.dropdown.Option(val, lbl) for val, lbl in bk_opts],
                                    disabled=active,
                                    on_select=lambda e, k=key: self._on_backend_change(k, e.control.value or 'auto'),
                                ),
                            ],
                            spacing=6,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        )
                    )

            actions: list[ft.Control] = []
            if active:
                state = '排队中' if job.state == 'queued' else '安装中'
                details.extend([ft.ProgressBar(value=job.progress, height=3), ft.Text(job.message, size=11)])
                actions.append(ft.TextButton(
                    '取消中' if job.cancel.is_set() else '取消',
                    disabled=job.cancel.is_set(),
                    on_click=lambda _, k=key: self.store.cancel(k),
                ))
            elif info and info.state != 'unsupported':
                if info.update_available:
                    actions.append(ft.FilledButton(
                        f'更新 {info.latest_tag}' if info.latest_tag else '更新',
                        icon=ft.Icons.UPGRADE,
                        on_click=lambda _, k=key: self.start(k),
                    ))
                else:
                    label = '重新安装' if info.managed else '安装副本' if info.state == 'external' else '安装'
                    actions.append(ft.TextButton(label, on_click=lambda _, k=key: self.start(k)))
                if info.managed:
                    actions.append(ft.IconButton(
                        ft.Icons.DELETE_OUTLINE,
                        tooltip='卸载',
                        icon_size=18,
                        on_click=lambda _, k=key: self.confirm_delete(k),
                    ))
            if job and job.state in {'error', 'cancelled'}:
                details.append(ft.Text(
                    job.message,
                    size=11,
                    color=ft.Colors.ERROR if job.state == 'error' else ft.Colors.ON_SURFACE_VARIANT,
                ))
            controls.extend([
                ft.Container(
                    ft.Row([
                        ft.Column(details, spacing=4, expand=True),
                        ft.Text(
                            state,
                            size=12,
                            width=76,
                            color=ft.Colors.PRIMARY if (info and info.update_available) else None,
                            weight=ft.FontWeight.W_600 if (info and info.update_available) else None,
                        ),
                        ft.Row(actions, tight=True, spacing=4),
                    ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    padding=ft.Padding.symmetric(vertical=10, horizontal=8),
                ),
                ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
            ])
        self.rows.controls = controls
        return True

    def start(self, key):
        try:
            self.store.start(key)
            self.message.visible = False
        except Exception as exc:
            self.message.value, self.message.visible = str(exc), True
        self._signature = None
        self.render()
        self.update()

    def _check_updates(self, _):
        if self._checking_updates:
            return
        self._checking_updates = True
        self._signature = None
        self.render()
        self.update()

        async def _do():
            try:
                self.inventory = await asyncio.to_thread(self.store.check_updates, force=True)
                self.message.visible = False
            except Exception as exc:
                self.message.value, self.message.visible = str(exc), True
            finally:
                self._checking_updates = False
                self._signature = None
                if self._alive:
                    self.render()
                    self.update()

        self._page.run_task(_do)

    def _install_missing(self, _):
        for key, info in self.inventory.items():
            if info.state in {'missing', 'broken'}:
                self.start(key)

    def _cancel_all(self, _):
        for key in self.store.jobs.copy():
            self.store.cancel(key)

    def _refresh(self, _):
        async def refresh():
            await self._scan()
            if self._alive:
                self.render()
                self.update()
        self._page.run_task(refresh)

    def confirm_delete(self, key):
        async def remove(_):
            self._page.pop_dialog()
            try:
                await asyncio.to_thread(self.store.delete, key)
                self.message.visible = False
            except Exception as exc:
                self.message.value, self.message.visible = str(exc), True
            await self._scan()
            self.render()
            self.update()
        self._page.show_dialog(ft.AlertDialog(
            title=ft.Text(f'卸载 {EXTENSIONS[key].name}？'),
            content=ft.Text(f'依赖它的功能需要重新安装后才能使用。\n{self.store.root / key}'),
            actions=[
                ft.TextButton('取消', on_click=lambda _: self._page.pop_dialog()),
                ft.FilledButton('卸载', on_click=remove),
            ],
        ))

    def _open_folder(self, _):
        self.store.root.mkdir(parents=True, exist_ok=True)
        if sys.platform == 'win32':
            os.startfile(str(self.store.root))
        else:
            subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(self.store.root)])


def show_extension_manager(page, config, focus=None, on_close=None):
    manager = ExtensionManager(page, config, focus)

    def dismissed(_=None):
        manager._alive = False
        if callable(on_close):
            try:
                on_close()
            except Exception:
                pass

    def close(_):
        page.pop_dialog()
        dismissed()

    page.show_dialog(ft.AlertDialog(
        modal=True,
        title=ft.Text('扩展管理', size=17, weight=ft.FontWeight.W_600),
        content=ft.Container(
            manager,
            width=max(540, min((page.width or 1120) - 100, 920)),
            height=max(340, min((page.height or 760) - 170, 540)),
        ),
        actions=[ft.TextButton('完成', on_click=close)],
        on_dismiss=dismissed,
        shape=ft.RoundedRectangleBorder(radius=10),
    ))
    return manager
