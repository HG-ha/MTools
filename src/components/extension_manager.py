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
                if info.can_rollback:
                    rb_lbl = f'回退 {info.rollback_tag}' if info.rollback_tag else '回退上一版'
                    actions.append(ft.OutlinedButton(
                        rb_lbl,
                        icon=ft.Icons.UNDO_ROUNDED,
                        tooltip='无需重新下载，立即离线切回更新前自动备份的上一可用版本',
                        on_click=lambda _, k=key: self.rollback(k),
                    ))
                if key in AI_ENGINE_KEYS:
                    actions.append(ft.TextButton(
                        '历史版本',
                        icon=ft.Icons.HISTORY_ROUNDED,
                        tooltip='查看官方近期发布版本并切换至指定历史版本',
                        on_click=lambda _, k=key: self.open_release_picker(k),
                    ))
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

    def start(self, key, target_tag: str = ''):
        try:
            self.store.start(key, target_tag=target_tag)
            self.message.visible = False
        except Exception as exc:
            self.message.value, self.message.visible = str(exc), True
        self._signature = None
        self.render()
        self.update()

    def rollback(self, key: str):
        async def _do_rb():
            try:
                await asyncio.to_thread(self.store.rollback, key)
                self.message.visible = False
                await self._scan()
            except Exception as exc:
                self.message.value, self.message.visible = str(exc), True
            self._signature = None
            if self._alive:
                self.render()
                self.update()

        self._page.run_task(_do_rb)

    def open_release_picker(self, key: str):
        spec = EXTENSIONS[key]
        cur_info = self.inventory.get(key)
        cur_tag = getattr(cur_info, 'installed_tag', '') if cur_info else ''
        body_col = ft.Column(
            [
                ft.Row(
                    [ft.ProgressRing(width=16, height=16, stroke_width=2), ft.Text('正在获取官方历史版本列表…', size=12)],
                    spacing=8,
                )
            ],
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            tight=True,
        )
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text(f'{spec.name} · 选择版本', size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(body_col, width=520, height=340),
            actions=[ft.TextButton('关闭', on_click=lambda _: __import__('utils.lifecycle', fromlist=['close_dialog']).close_dialog(self._page, dlg))],
        )
        self._page.show_dialog(dlg)

        async def _load_releases():
            try:
                releases = await asyncio.to_thread(self.store.list_available_ai_releases, key)
                if not releases:
                    body_col.controls = [ft.Text('暂无可用历史版本', size=12, color=ft.Colors.ON_SURFACE_VARIANT)]
                else:
                    rows: list[ft.Control] = []
                    for idx, rel in enumerate(releases):
                        tag = rel['tag']
                        is_cur = bool(cur_tag and cur_tag == tag)
                        mb_txt = f"{rel['size_bytes'] / 1048576:.1f} MB" if rel.get('size_bytes') else ''
                        meta_parts = [p for p in (rel.get('published_at', ''), rel.get('backend', '').upper(), mb_txt) if p]
                        badges = []
                        if idx == 0:
                            badges.append(status_pill('最新', tone='info'))
                        if is_cur:
                            badges.append(status_pill('当前已装', tone='ok'))
                        rows.append(
                            ft.Container(
                                content=ft.Row(
                                    [
                                        ft.Column(
                                            [
                                                ft.Row([ft.Text(tag, size=13, weight=ft.FontWeight.W_600), *badges], spacing=6),
                                                ft.Text(' · '.join(meta_parts), size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                            ],
                                            spacing=2,
                                            tight=True,
                                            expand=True,
                                        ),
                                        ft.OutlinedButton(
                                            '当前版本' if is_cur else '切换至此版',
                                            disabled=is_cur,
                                            on_click=lambda _, t=tag: (__import__('utils.lifecycle', fromlist=['close_dialog']).close_dialog(self._page, dlg), self.start(key, target_tag=t)),
                                        ),
                                    ],
                                    spacing=8,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                                border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)),
                            )
                        )
                    body_col.controls = rows
            except Exception as exc:
                body_col.controls = [ft.Text(f'获取版本列表失败：{exc}', size=12, color=ft.Colors.ERROR)]
            try:
                body_col.update()
            except Exception:
                pass

        self._page.run_task(_load_releases)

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
        dlg_ref: list = [None]
        async def remove(_):
            from utils.lifecycle import close_dialog
            close_dialog(self._page, dlg_ref[0])
            try:
                await asyncio.to_thread(self.store.delete, key)
                self.message.visible = False
            except Exception as exc:
                self.message.value, self.message.visible = str(exc), True
            await self._scan()
            self.render()
            self.update()
        dlg_ref[0] = ft.AlertDialog(
            title=ft.Text(f'卸载 {EXTENSIONS[key].name}？'),
            content=ft.Text(f'依赖它的功能需要重新安装后才能使用。\n{self.store.root / key}'),
            actions=[
                ft.TextButton('取消', on_click=lambda _: __import__('utils.lifecycle', fromlist=['close_dialog']).close_dialog(self._page, dlg_ref[0])),
                ft.FilledButton('卸载', on_click=remove),
            ],
        )
        self._page.show_dialog(dlg_ref[0])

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

    def close(_=None):
        from utils.lifecycle import close_dialog
        close_dialog(page, dlg)
        dismissed()

    from components.workspace_ui import workspace_dialog
    dlg = workspace_dialog(
        page,
        title='扩展管理',
        icon=ft.Icons.EXTENSION_OUTLINED,
        width=max(540, min(int((page.width or 1120) - 120), 860)),
        height=max(320, min(int((page.height or 760) - 180), 500)),
        content=manager,
        actions=[ft.FilledButton('完成', on_click=close)],
        on_close=close,
    )
    dlg.on_dismiss = dismissed
    page.show_dialog(dlg)
    return manager
