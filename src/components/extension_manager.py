"""Compact external-tool inventory shared by settings and dependent tools."""

import asyncio
import os
import subprocess
import sys

import flet as ft

from services.extension_store import EXTENSIONS, get_extension_store
from services.model_store import ACTIVE_DOWNLOAD_STATES


class ExtensionManager(ft.Container):
    def __init__(self, page, config, focus=None):
        super().__init__(expand=True)
        self._page = page
        self.store = get_extension_store(config)
        self.focus = focus
        self.inventory = {}
        self._alive = False
        self._signature = None
        self._terminal = None
        self.summary = ft.Text('正在检测扩展…', size=13)
        self.message = ft.Text(size=12, color=ft.Colors.ERROR, visible=False)
        self.rows = ft.ListView(expand=True, spacing=0)
        self.install_missing = ft.TextButton('安装缺失扩展', icon=ft.Icons.DOWNLOAD, on_click=self._install_missing)
        self.content = ft.Column([
            ft.Row([self.summary, self.install_missing,
                    ft.TextButton('取消安装', on_click=self._cancel_all),
                    ft.IconButton(ft.Icons.REFRESH, tooltip='重新检测', on_click=self._refresh)], spacing=4, wrap=True),
            self.message, self.rows,
            ft.Row([ft.Text(f'扩展目录：{self.store.root}', size=11, selectable=True, expand=True,
                            color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.IconButton(ft.Icons.FOLDER_OPEN, tooltip='打开扩展目录', on_click=self._open_folder)], spacing=8),
            ft.Text('跟随设置中的数据存储位置。关闭此窗口后安装仍会继续。', size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=8, expand=True)
        self.render()

    def did_mount(self):
        self._alive = True
        self._page.run_task(self._poll)

    def will_unmount(self):
        self._alive = False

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

    def render(self):
        jobs = self.store.jobs.copy()
        signature = (tuple(self.inventory.items()), tuple((key, job.state, round(job.progress, 3), job.message)
                     for key, job in jobs.items()))
        if signature == self._signature:
            return False
        self._signature = signature
        controls = []
        available = sum(info.state in {'installed', 'external'} for info in self.inventory.values())
        self.summary.value = f'可用 {available} 项 · 共 {len(EXTENSIONS)} 项'
        self.install_missing.disabled = not any(info.state in {'missing', 'broken'} for info in self.inventory.values())
        for key, spec in sorted(EXTENSIONS.items(), key=lambda item: item[0] != self.focus):
            info, job = self.inventory.get(key), jobs.get(key)
            active = job is not None and job.state in ACTIVE_DOWNLOAD_STATES
            state = {'installed': '已安装', 'external': '外部工具', 'missing': '未安装',
                     'broken': '需要修复', 'unsupported': '无需安装'}.get(info.state if info else '', '检测中…')
            details = [ft.Text(spec.name, size=14, weight=ft.FontWeight.W_500),
                       ft.Text(spec.purpose, size=12, color=ft.Colors.ON_SURFACE_VARIANT)]
            if info:
                details.append(ft.Text(info.version or info.message, size=11,
                                       color=ft.Colors.ON_SURFACE_VARIANT, max_lines=2))
                if info.path:
                    details.append(ft.Text(info.path, size=11, selectable=True, max_lines=2,
                                           color=ft.Colors.ON_SURFACE_VARIANT))
            actions = []
            if active:
                state = '排队中' if job.state == 'queued' else '安装中'
                details.extend([ft.ProgressBar(value=job.progress, height=3), ft.Text(job.message, size=11)])
                actions.append(ft.TextButton('取消中' if job.cancel.is_set() else '取消',
                    disabled=job.cancel.is_set(), on_click=lambda _, k=key: self.store.cancel(k)))
            elif info and info.state != 'unsupported':
                label = '重新安装' if info.managed else '安装副本' if info.state == 'external' else '安装'
                actions.append(ft.TextButton(label, on_click=lambda _, k=key: self.start(k)))
                if info.managed:
                    actions.append(ft.IconButton(ft.Icons.DELETE_OUTLINE, tooltip='卸载', icon_size=18,
                                                 on_click=lambda _, k=key: self.confirm_delete(k)))
            if job and job.state in {'error', 'cancelled'}:
                details.append(ft.Text(job.message, size=11, color=ft.Colors.ERROR if job.state == 'error'
                                       else ft.Colors.ON_SURFACE_VARIANT))
            controls.extend([ft.Container(ft.Row([
                ft.Column(details, spacing=4, expand=True), ft.Text(state, size=12, width=76),
                ft.Row(actions, tight=True, spacing=0),
            ], spacing=12), padding=ft.Padding.symmetric(vertical=12, horizontal=8)),
                ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT)])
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
        self._page.show_dialog(ft.AlertDialog(title=ft.Text(f'卸载 {EXTENSIONS[key].name}？'),
            content=ft.Text(f'依赖它的功能需要重新安装后才能使用。\n{self.store.root / key}'),
            actions=[ft.TextButton('取消', on_click=lambda _: self._page.pop_dialog()),
                     ft.FilledButton('卸载', on_click=remove)]))

    def _open_folder(self, _):
        self.store.root.mkdir(parents=True, exist_ok=True)
        if sys.platform == 'win32':
            os.startfile(str(self.store.root))
        else:
            subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(self.store.root)])


def show_extension_manager(page, config, focus=None):
    manager = ExtensionManager(page, config, focus)
    def dismissed(_=None):
        manager._alive = False
    def close(_):
        page.pop_dialog()
        dismissed()
    page.show_dialog(ft.AlertDialog(modal=True, title=ft.Text('扩展管理', size=20),
        content=ft.Container(manager, width=max(520, min((page.width or 1120)-100, 960)),
                             height=max(320, min((page.height or 760)-190, 520))),
        actions=[ft.TextButton('完成', on_click=close)], on_dismiss=dismissed,
        shape=ft.RoundedRectangleBorder(radius=12)))
    return manager
