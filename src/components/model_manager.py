"""Compact model inventory shared by settings and model-using tools."""
import asyncio
import time

import flet as ft

from components.workspace_ui import workspace_dropdown, workspace_text_field
from services.model_store import ACTIVE_DOWNLOAD_STATES, FAMILIES, get_model_store


def size_label(size):
    return f"{size / 1073741824:.2f} GB" if size >= 1073741824 else f"{size / 1048576:.1f} MB"


class ModelManager(ft.Container):
    def __init__(self, page, config_service, family=None, model_id=None):
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.store = get_model_store(config_service)
        self.focus_id = model_id
        self.selected = set()
        self.filtered_ids = []
        self._alive = False
        self._signature = None
        self._inventory_signature = None
        self._inventory_at = 0
        self.expand = True
        self.summary = ft.Text(size=13, color=ft.Colors.ON_SURFACE_VARIANT)
        self.search = workspace_text_field(hint_text="搜索模型或用途", prefix_icon=ft.Icons.SEARCH,
                                           expand=True, on_change=self._filter)
        self.category = workspace_dropdown(value=family or "all", width=195, label="用途",
            options=[ft.dropdown.Option("all", "全部用途")] + [
                ft.dropdown.Option(key, value[0]) for key, value in FAMILIES.items()],
            on_select=self._filter)
        self.status = workspace_dropdown(value="all", width=145, label="状态",
            options=[ft.dropdown.Option(key, label) for key, label in [
                ("all", "全部状态"), ("downloaded", "已下载"), ("missing", "未下载"),
                ("partial", "文件不完整"), ("downloading", "下载任务")]], on_select=self._filter)
        self.select_all = ft.Checkbox(label="全选当前结果", value=False, tristate=True,
                                      on_change=self._toggle_filtered)
        self.selection_text = ft.Text("已选 0 个", size=12)
        self.download_selected = ft.TextButton("批量下载", icon=ft.Icons.DOWNLOAD,
                                               on_click=self._download_selected)
        self.cancel_selected = ft.TextButton("取消下载", on_click=self._cancel_selected)
        self.delete_selected = ft.TextButton("批量删除", icon=ft.Icons.DELETE_OUTLINE,
                                             on_click=lambda _: self.confirm_delete_many(self.selected))
        self.clear_selected = ft.TextButton("取消选择", on_click=self._clear_selected)
        self.bulk_bar = ft.Row([ft.Container(self.select_all, width=155), self.selection_text, self.download_selected,
                                self.cancel_selected, self.delete_selected, self.clear_selected],
                               spacing=8, wrap=True)
        self.rows = ft.ListView(expand=True, spacing=0)
        self.message = ft.Text(size=12, color=ft.Colors.ERROR, visible=False)
        self.location_text = ft.Text(
            f"数据目录：{config_service.get_data_dir()}\n"
            f"模型目录：{config_service.get_models_dir()}（跟随数据存储设置）",
            size=11, selectable=True, color=ft.Colors.ON_SURFACE_VARIANT)
        self.content = ft.Column([
            ft.Text("下载一次，多个工具共用。关闭此窗口后，下载仍会继续。", size=13,
                    color=ft.Colors.ON_SURFACE_VARIANT),
            self.summary,
            ft.Row([self.search, self.category, self.status], spacing=10),
            self.bulk_bar,
            self.message,
            self.rows,
            self.location_text,
        ], spacing=10, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.refresh()

    def did_mount(self):
        self._alive = True
        self._page.run_task(self._poll)

    def will_unmount(self):
        self._alive = False

    async def _poll(self):
        while self._alive:
            await asyncio.sleep(0.5)
            if self._alive and self.refresh():
                try:
                    self.rows.update()
                    self.summary.update()
                    self.bulk_bar.update()
                except RuntimeError:
                    break

    def _filter(self, _):
        self._signature = None
        self.refresh()
        self.rows.update()
        self.bulk_bar.update()

    def refresh(self):
        jobs = self.store.jobs.copy()
        inventory_signature = tuple((key, job.state) for key, job in jobs.items())
        if inventory_signature != self._inventory_signature or time.monotonic() - self._inventory_at >= 5:
            self._inventory = {key: self.store.inventory(spec) for key, spec in self.store.catalog.items()}
            self._disk_usage = self.store.disk_usage()
            self._inventory_at = time.monotonic()
            self._inventory_signature = inventory_signature
        inventory = self._inventory
        usage = {key: self.store.in_use(spec) for key, spec in self.store.catalog.items()}
        signature = (tuple(inventory.items()), tuple((key, job.state, round(job.progress, 3), job.message)
                     for key, job in jobs.items()), tuple(usage.items()),
                     self.search.value, self.category.value, self.status.value, tuple(sorted(self.selected)))
        if signature == self._signature:
            return False
        self._signature = signature
        installed = sum(state == "downloaded" for state, _ in inventory.values())
        downloading = sum(job.state == "downloading" for job in jobs.values())
        queued = sum(job.state == "queued" for job in jobs.values())
        self.summary.value = f"已下载 {installed} / {len(inventory)} 个模型    ·    占用 {size_label(self._disk_usage)}    ·    下载中 {downloading} · 排队 {queued}"
        query = (self.search.value or "").strip().lower()
        specs = sorted(self.store.catalog.values(), key=lambda s: (
            s.id != self.focus_id, not (s.id in jobs and jobs[s.id].state in ACTIVE_DOWNLOAD_STATES),
            inventory[s.id][0] != "downloaded", s.family, s.name))
        controls = []
        self.filtered_ids = []
        for spec in specs:
            state, disk = inventory[spec.id]
            job = jobs.get(spec.id)
            active = job is not None and job.state in ACTIVE_DOWNLOAD_STATES
            if self.category.value != "all" and self.category.value != spec.family:
                continue
            if self.status.value != "all" and self.status.value != ("downloading" if active else state):
                continue
            if query and query not in f"{spec.name} {spec.key} {FAMILIES[spec.family][2]} {spec.description}".lower():
                continue
            self.filtered_ids.append(spec.id)
            label = {"downloaded": "已下载", "partial": "文件不完整", "missing": "未下载"}[state]
            used = usage[spec.id]
            if used:
                label = "工具中使用"
            details = ft.Column([
                ft.Text(spec.name, size=14, weight=ft.FontWeight.W_500),
                ft.Text(FAMILIES[spec.family][2], size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Text(spec.description, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
            ], spacing=3, expand=True)
            actions = []
            if active:
                details.controls.extend([ft.Container(
                    ft.Semantics(content=ft.ProgressBar(value=job.progress, height=3, bar_height=3),
                                 exclude_semantics=True), height=3),
                                         ft.Text(job.message, size=11, color=ft.Colors.PRIMARY)])
                actions.append(ft.TextButton("取消中" if job.cancel.is_set() else "取消",
                    disabled=job.cancel.is_set(), on_click=lambda _, key=spec.id: self.cancel(key)))
            elif state != "downloaded":
                title = "重试" if job and job.state in ("error", "cancelled") else "继续下载" if state == "partial" else "下载"
                actions.append(ft.TextButton(title, icon=ft.Icons.DOWNLOAD,
                                             on_click=lambda _, key=spec.id: self.download(key)))
            if job and job.state == "error":
                details.controls.append(ft.Text(f"下载失败：{job.message}", size=11, color=ft.Colors.ERROR))
            elif job and job.state == "cancelled" and state != "downloaded":
                details.controls.append(ft.Text("已取消 · 可继续下载", size=11, color=ft.Colors.ON_SURFACE_VARIANT))
            if state != "missing" and not active:
                actions.append(ft.IconButton(ft.Icons.DELETE_OUTLINE, icon_size=18, tooltip="删除本地文件",
                    disabled=used, on_click=lambda _, key=spec.id: self.confirm_delete(key)))
            controls.extend([ft.Container(ft.Row([
                ft.Container(ft.Checkbox(value=spec.id in self.selected,
                    tooltip=f"选择 {spec.name}",
                    on_change=lambda e, key=spec.id: self._select(key, e.control.value)), width=32),
                ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE if state == "downloaded" else ft.Icons.DOWNLOAD_OUTLINED,
                        size=20, color=ft.Colors.PRIMARY if state == "downloaded" else ft.Colors.ON_SURFACE_VARIANT),
                details,
                ft.Column([ft.Text(("排队中" if job.state == "queued" else "下载中") if active else label, size=12),
                           ft.Text(size_label(disk) if disk else f"约 {spec.size_mb} MB", size=11,
                                   color=ft.Colors.ON_SURFACE_VARIANT)], spacing=3, width=94),
                ft.Row(actions, spacing=0, tight=True),
            ], spacing=12), padding=ft.Padding.symmetric(horizontal=8, vertical=12),
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW if spec.id == self.focus_id else None,
                border_radius=8), ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT)])
        self.rows.controls = controls or [ft.Container(ft.Text("没有符合条件的模型", text_align=ft.TextAlign.CENTER), padding=32)]
        filtered = set(self.filtered_ids)
        checked = self.selected & filtered
        self.select_all.value = True if filtered and checked == filtered else None if checked else False
        self.select_all.disabled = not filtered
        hidden = len(self.selected - filtered)
        estimated = sum(self.store.catalog[key].size_mb for key in self.selected
                        if inventory[key][0] != "downloaded") * 1048576
        self.selection_text.value = f"已选 {len(self.selected)} 个" + (
            f" · 待下载约 {size_label(estimated)}" if estimated else "") + (
            f"（筛选外 {hidden} 个）" if hidden else "")
        self.download_selected.disabled = not any(inventory[key][0] != "downloaded" and not (
            key in jobs and jobs[key].state in ACTIVE_DOWNLOAD_STATES) for key in self.selected)
        self.cancel_selected.disabled = not any(key in jobs and jobs[key].state in ACTIVE_DOWNLOAD_STATES
                                                for key in self.selected)
        self.delete_selected.disabled = not any(inventory[key][0] != "missing" for key in self.selected)
        self.clear_selected.disabled = not self.selected
        return True

    def _selection_changed(self):
        self._signature = None
        self.refresh()
        self.rows.update()
        self.bulk_bar.update()

    def _select(self, key, checked):
        if checked:
            self.selected.add(key)
        else:
            self.selected.discard(key)
        self._selection_changed()

    def _toggle_filtered(self, _):
        keys = set(self.filtered_ids)
        if keys <= self.selected:
            self.selected.difference_update(keys)
        else:
            self.selected.update(keys)
        self._selection_changed()

    def _clear_selected(self, _):
        self.selected.clear()
        self._selection_changed()

    def _download_selected(self, _):
        errors, started = [], 0
        for key in sorted(self.selected):
            if self.store.inventory(self.store.catalog[key])[0] == "downloaded":
                continue
            if key in self.store.jobs and self.store.jobs[key].state in ACTIVE_DOWNLOAD_STATES:
                continue
            try:
                self.store.start(key)
                started += 1
            except Exception as error:
                errors.append(f"{self.store.catalog[key].name}: {error}")
        self.message.value = f"已加入 {started} 个下载任务，最多同时下载 2 个。" + ("\n" + "\n".join(errors) if errors else "")
        self.message.color = ft.Colors.ERROR if errors else ft.Colors.ON_SURFACE_VARIANT
        self.message.visible = True
        self._signature = None
        self.refresh()
        self.update()

    def _cancel_selected(self, _):
        count = sum(key in self.store.jobs and self.store.jobs[key].state in ACTIVE_DOWNLOAD_STATES
                    for key in self.selected)
        for key in self.selected:
            self.store.cancel(key)
        self.message.value = f"已请求取消 {count} 个下载任务，已完成的文件会保留。"
        self.message.color, self.message.visible = ft.Colors.ON_SURFACE_VARIANT, True
        self._signature = None
        self.refresh()
        self.update()

    def download(self, key):
        try:
            self.store.start(key)
            self.message.visible = False
        except Exception as error:
            self.message.value, self.message.visible = str(error), True
        self._signature = None
        self.refresh()
        self.update()

    def cancel(self, key):
        self.store.cancel(key)
        self._signature = None
        self.refresh()
        self.update()

    def confirm_delete(self, key):
        self.confirm_delete_many([key])

    def confirm_delete_many(self, keys):
        candidates = [self.store.catalog[key] for key in set(keys)
                      if self.store.inventory(self.store.catalog[key])[0] != "missing"]
        eligible = [spec for spec in candidates if not self.store.busy(spec)]
        skipped = len(candidates) - len(eligible)
        if not eligible:
            self.message.value = "没有可删除的模型；请先释放使用中的模型或取消下载。"
            self.message.color, self.message.visible = ft.Colors.ON_SURFACE_VARIANT, True
            self.message.update()
            return

        dlg_ref: list = [None]
        def delete(_):
            try:
                removed = self.store.delete_many([spec.id for spec in eligible])
                self.message.value = "文件已删除，共用文件会保留。" if removed else "文件由其他模型共用，已保留。"
                self.message.color = ft.Colors.ON_SURFACE_VARIANT
                self.selected.difference_update(spec.id for spec in eligible)
            except Exception as error:
                self.message.value, self.message.color = str(error), ft.Colors.ERROR
            self.message.visible = True
            from utils.lifecycle import close_dialog
            close_dialog(self._page, dlg_ref[0])
            self._signature = None
            self._inventory_signature = None
            self.refresh()
            self._page.update()

        dlg_ref[0] = ft.AlertDialog(title=ft.Text(f"删除 {len(eligible)} 个模型的文件？"),
            content=ft.Column([
                ft.Text("删除后需要重新下载。其他模型仍需使用的共用文件会保留。", size=13),
                *([ft.Text(f"另有 {skipped} 个模型正在使用或下载，将保留。", size=12)] if skipped else []),
                ft.Container(ft.Column([ft.Text(spec.name, size=12) for spec in eligible],
                                       scroll=ft.ScrollMode.AUTO, spacing=6),
                             height=min(220, len(eligible) * 26)),
            ], tight=True, width=460, spacing=12),
            actions=[ft.TextButton("取消", on_click=lambda _: __import__("utils.lifecycle", fromlist=["close_dialog"]).close_dialog(self._page, dlg_ref[0])),
                     ft.TextButton("删除", on_click=delete, style=ft.ButtonStyle(color=ft.Colors.ERROR))])
        self._page.show_dialog(dlg_ref[0])


def show_model_manager(page, config_service, family=None, model_id=None):
    manager = ModelManager(page, config_service, family, model_id)
    height = max(320, min((page.height or 760) - 190, 680))
    width = max(620, min((page.width or 1120) - 120, 1040))
    closed = False

    def dismissed(_=None):
        nonlocal closed
        if closed:
            return
        closed = True
        manager._alive = False
        manager.store.notify_tools()
        page.update()

    def close(_=None):
        from utils.lifecycle import close_dialog
        close_dialog(page, dlg)
        dismissed()

    from components.workspace_ui import workspace_dialog
    dlg = workspace_dialog(
        page,
        title="模型管理",
        icon=ft.Icons.AUTO_AWESOME_OUTLINED,
        width=int(width),
        height=int(height),
        content=manager,
        actions=[ft.FilledButton("完成", on_click=close)],
        on_close=close,
    )
    dlg.on_dismiss = dismissed
    page.show_dialog(dlg)
    return manager
