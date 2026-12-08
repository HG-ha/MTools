# -*- coding: utf-8 -*-
"""工具流水线 (Workflow 可视化批处理编排) 视图模块。

提供全可视化的多步工具编排卡片、分类搜索工具选择器与参数表单，
用户无需接触任何 JSON 或内部 tool_id 即可自由串联、保存并批量运行多步工作流。
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft

from components.workspace_ui import (
    workspace_switch,
    FileWorkspaceColumn,
    ResizableSplitRow,
    empty_state_box,
    pinned_action_bar,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.workflow_service import (
    WorkflowService,
    coerce_step_param_value,
    describe_workflow_step,
    describe_workflow_steps,
    get_pipeline_tool_catalog,
    get_tool_param_form_specs,
)
from utils import format_file_size, logger
from utils.file_utils import get_directory_path, pick_files, reveal_in_file_manager


_CATEGORY_TONES: dict[str, str] = {
    "image": "info",
    "video": "warn",
    "audio": "ok",
    "others": "neutral",
    "dev": "neutral",
}


class VisualPipelineBuilder(ft.Column):
    """可复用的全可视化工具流水线步骤编排器（供『工具流水线』主视图与『目录监控』弹窗共用）。"""

    def __init__(
        self,
        page: ft.Page,
        workflow_service: WorkflowService,
        *,
        initial_preset_name: str = "",
        on_change: Optional[Callable[[], None]] = None,
        on_preset_saved: Optional[Callable[[str], None]] = None,
        on_toast: Optional[Callable[[str, bool], None]] = None,
    ) -> None:
        super().__init__(expand=True, spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self._page = page
        self.workflow_service = workflow_service
        self._on_change = on_change
        self._on_preset_saved = on_preset_saved
        self._on_toast = on_toast

        self._catalog: list[dict[str, Any]] = get_pipeline_tool_catalog()
        self._catalog_by_id: dict[str, dict[str, Any]] = {c["tool_id"]: c for c in self._catalog}
        self.steps: list[dict[str, Any]] = []
        self._expanded_more: set[int] = set()

        presets = self.workflow_service.list_presets()
        chosen_name = initial_preset_name if any(p["name"] == initial_preset_name for p in presets) else (presets[0]["name"] if presets else "")

        self.preset_dropdown = workspace_dropdown(
            label="工作流模板 / 我的预设",
            value=chosen_name,
            options=[
                ft.dropdown.Option(
                    key=p["name"],
                    text=f"{p['name']} ({len(p.get('steps') or [])}步)" + ("" if p.get("builtin") else " · 自定义"),
                )
                for p in presets
            ],
            dense=True,
            expand=True,
            on_select=self._on_preset_select,
        )
        self.delete_preset_btn = ft.IconButton(
            icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
            icon_size=18,
            tooltip="删除当前自定义预设",
            visible=False,
            on_click=self._on_delete_current_preset,
        )

        top_bar = ft.Row(
            controls=[
                self.preset_dropdown,
                ft.FilledTonalButton(
                    "添加步骤",
                    icon=ft.Icons.ADD_ROUNDED,
                    on_click=lambda _: self._open_tool_picker_dialog(replace_index=None),
                ),
                ft.OutlinedButton(
                    "新建空白",
                    icon=ft.Icons.NOTE_ADD_OUTLINED,
                    on_click=self._on_new_blank,
                ),
                ft.OutlinedButton(
                    "保存预设",
                    icon=ft.Icons.SAVE_OUTLINED,
                    on_click=self._open_save_preset_dialog,
                ),
                self.delete_preset_btn,
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.summary_txt = ft.Text(
            "",
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        summary_banner = ft.Container(
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=10, vertical=7),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.ACCOUNT_TREE_OUTLINED, size=16, color=ft.Colors.PRIMARY),
                    ft.Column(
                        controls=[self.summary_txt],
                        spacing=0,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        self.steps_col = ft.Column(
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.controls = [top_bar, summary_banner, self.steps_col]
        self._load_preset_by_name(chosen_name)

    def _emit_toast(self, msg: str, error: bool = False) -> None:
        if self._on_toast:
            self._on_toast(msg, error)
            return
        if self._page:
            color = ft.Colors.ERROR if error else ft.Colors.GREEN
            self._page.show_dialog(
                ft.SnackBar(content=ft.Text(msg, color=ft.Colors.WHITE), bgcolor=color, duration=2400)
            )

    def _safe_update(self, ctrl: Optional[ft.Control] = None) -> None:
        try:
            if ctrl is not None and getattr(ctrl, "page", None) is not None:
                ctrl.update()
            elif self._page is not None:
                self._page.update()
        except Exception:
            pass

    def _notify_changed(self) -> None:
        self._refresh_summary_only()
        if self._on_change:
            self._on_change()

    def _refresh_preset_dropdown_options(self, selected_name: str = "") -> None:
        presets = self.workflow_service.list_presets()
        self.preset_dropdown.options = [
            ft.dropdown.Option(
                key=p["name"],
                text=f"{p['name']} ({len(p.get('steps') or [])}步)" + ("" if p.get("builtin") else " · 自定义"),
            )
            for p in presets
        ]
        if selected_name and any(p["name"] == selected_name for p in presets):
            self.preset_dropdown.value = selected_name
        elif presets and not any(p["name"] == self.preset_dropdown.value for p in presets):
            self.preset_dropdown.value = presets[0]["name"]

        cur = next((p for p in presets if p["name"] == self.preset_dropdown.value), None)
        self.delete_preset_btn.visible = bool(cur and not cur.get("builtin", False))

    def _load_preset_by_name(self, name: str) -> None:
        presets = self.workflow_service.list_presets()
        matched = next((p for p in presets if p["name"] == name), presets[0] if presets else None)
        self._expanded_more.clear()
        if matched is not None:
            self.steps = copy.deepcopy(list(matched.get("steps") or []))
            self.delete_preset_btn.visible = not bool(matched.get("builtin", False))
        else:
            self.steps = []
            self.delete_preset_btn.visible = False
        self._render_steps()

    def _on_preset_select(self, _e=None) -> None:
        self._load_preset_by_name(str(self.preset_dropdown.value or ""))
        if self._on_change:
            self._on_change()
        self._safe_update()

    def _on_new_blank(self, _e=None) -> None:
        self.steps = []
        self._expanded_more.clear()
        self._render_steps()
        if self._on_change:
            self._on_change()
        self._safe_update()

    def _on_delete_current_preset(self, _e=None) -> None:
        cur_name = str(self.preset_dropdown.value or "").strip()
        if not cur_name:
            return
        if self.workflow_service.delete_preset(cur_name):
            self._refresh_preset_dropdown_options()
            self._load_preset_by_name(str(self.preset_dropdown.value or ""))
            self._emit_toast(f"已删除预设：{cur_name}")
            if self._on_preset_saved:
                self._on_preset_saved(str(self.preset_dropdown.value or ""))
            if self._on_change:
                self._on_change()
            self._safe_update()

    def _refresh_summary_only(self) -> None:
        if not self.steps:
            self.summary_txt.value = "当前流程为空：点击右上角或下方「添加步骤」，从图片、视频、音频、文档工具中挑选步骤串联"
        else:
            self.summary_txt.value = f"共 {len(self.steps)} 步：{describe_workflow_steps(self.steps)}"

    def _render_steps(self) -> None:
        self._refresh_summary_only()
        items: list[ft.Control] = []

        if not self.steps:
            items.append(
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=24, horizontal=16),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                    content=ft.Column(
                        controls=[
                            ft.Icon(ft.Icons.ADD_TASK_ROUNDED, size=34, color=ft.Colors.PRIMARY),
                            ft.Text("还没有添加处理步骤", size=14, weight=ft.FontWeight.W_600),
                            ft.Text(
                                "点击下方按钮挑选第 1 个工具（如：去除 EXIF、调整尺寸、视频静音切除、图片合成 PDF 等），系统会自动将上一步输出传入下一步",
                                size=12,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                text_align=ft.TextAlign.CENTER,
                            ),
                            ft.FilledButton(
                                "选择第 1 个处理工具",
                                icon=ft.Icons.ADD_ROUNDED,
                                on_click=lambda _: self._open_tool_picker_dialog(replace_index=None),
                            ),
                        ],
                        spacing=8,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
            self.steps_col.controls = items
            return

        total = len(self.steps)
        for idx, step in enumerate(self.steps):
            items.append(self._build_step_card(idx, step, total))
            if idx + 1 < total:
                items.append(
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.ARROW_DOWNWARD_ROUNDED, size=15, color=ft.Colors.PRIMARY),
                            ft.Text("自动把上一步处理结果传给下一步", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=4,
                        alignment=ft.MainAxisAlignment.CENTER,
                    )
                )

        items.append(
            ft.Container(
                padding=ft.Padding.only(top=4, bottom=8),
                alignment=ft.Alignment.CENTER,
                content=ft.FilledTonalButton(
                    "继续添加下一步工具",
                    icon=ft.Icons.ADD_ROUNDED,
                    on_click=lambda _: self._open_tool_picker_dialog(replace_index=None),
                ),
            )
        )
        self.steps_col.controls = items

    def _build_step_card(self, idx: int, step: dict[str, Any], total: int) -> ft.Control:
        tid = str(step.get("tool_id") or "").strip()
        cat_info = self._catalog_by_id.get(tid)
        cat_prefix = tid.split(".", 1)[0] if "." in tid else "others"
        tool_name = cat_info["name"] if cat_info else tid
        tool_desc = cat_info["summary"] if cat_info else ""
        cat_label = cat_info["category_label"] if cat_info else "工具"
        tone = _CATEGORY_TONES.get(cat_prefix, "neutral")

        form_specs = cat_info["param_specs"] if cat_info else get_tool_param_form_specs(tid)
        cur_params: dict[str, Any] = step.setdefault("params", {})

        header_row = ft.Row(
            controls=[
                status_pill(f"步骤 {idx + 1}", tone="info"),
                status_pill(cat_label, tone=tone),
                ft.Text(tool_name, size=14, weight=ft.FontWeight.W_600),
                ft.Text(
                    tool_desc if tool_desc != tool_name else "",
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
                ft.TextButton(
                    "更换工具",
                    icon=ft.Icons.SWAP_HORIZ_ROUNDED,
                    on_click=lambda _, i=idx: self._open_tool_picker_dialog(replace_index=i),
                ),
                ft.IconButton(
                    icon=ft.Icons.ARROW_UPWARD_ROUNDED,
                    icon_size=16,
                    width=28,
                    height=28,
                    padding=0,
                    disabled=(idx == 0),
                    tooltip="上移此步",
                    on_click=lambda _, i=idx: self._move_step(i, -1),
                ),
                ft.IconButton(
                    icon=ft.Icons.ARROW_DOWNWARD_ROUNDED,
                    icon_size=16,
                    width=28,
                    height=28,
                    padding=0,
                    disabled=(idx >= total - 1),
                    tooltip="下移此步",
                    on_click=lambda _, i=idx: self._move_step(i, 1),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                    icon_size=16,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="删除此步",
                    on_click=lambda _, i=idx: self._remove_step(i),
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        primary_specs = [s for s in form_specs if s.get("primary") or s["name"] in cur_params]
        secondary_specs = [s for s in form_specs if s not in primary_specs]

        body_rows: list[ft.Control] = [header_row]

        if not form_specs:
            body_rows.append(
                ft.Text("无需额外配置参数，将自动处理输入文件。", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
            )
        else:
            if primary_specs:
                body_rows.append(
                    ft.Row(
                        controls=[self._build_param_widget(step, sp) for sp in primary_specs],
                        spacing=10,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    )
                )
            if secondary_specs:
                is_open = idx in self._expanded_more
                adv_row = ft.Row(
                    controls=[self._build_param_widget(step, sp) for sp in secondary_specs],
                    spacing=10,
                    run_spacing=8,
                    wrap=True,
                    visible=is_open,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )

                def _toggle_adv(_e, i=idx, box=adv_row, btn_ref_list=[]) -> None:
                    if i in self._expanded_more:
                        self._expanded_more.remove(i)
                        box.visible = False
                    else:
                        self._expanded_more.add(i)
                        box.visible = True
                    if btn_ref_list:
                        btn_ref_list[0].content = (
                            f"收起更多选项 ({len(secondary_specs)})"
                            if box.visible
                            else f"展开更多可选项 ({len(secondary_specs)})"
                        )
                    self._safe_update()

                btn_holder: list[ft.TextButton] = []
                toggle_btn = ft.TextButton(
                    f"收起更多选项 ({len(secondary_specs)})" if is_open else f"展开更多可选项 ({len(secondary_specs)})",
                    icon=ft.Icons.TUNE_ROUNDED,
                    on_click=lambda ev, fn=_toggle_adv: fn(ev),
                )
                btn_holder.append(toggle_btn)
                toggle_btn.on_click = lambda ev, i=idx, bx=adv_row, bh=btn_holder: _toggle_adv(ev, i, bx, bh)
                body_rows.append(ft.Row([toggle_btn], spacing=4))
                body_rows.append(adv_row)

        if cat_info and cat_info.get("supports_merge"):
            auto_merge = (
                tid in ("image.puzzle.merge", "video.ts_merge")
                or (tid == "others.pdf_tool" and cur_params.get("pdf_action") in ("merge", "images_to_pdf"))
                or (tid == "video.trim_merge" and cur_params.get("video_edit_mode") == "merge")
                or (tid == "audio.edit" and cur_params.get("audio_edit_mode") == "concat")
            )
            merge_chk = ft.Checkbox(
                label="多文件合并输出（将本批全部输入文件合并为单份结果文件）",
                value=bool(step.get("batch_merge", auto_merge)),
                on_change=lambda ev, st=step: self._on_toggle_merge(st, bool(ev.control.value)),
            )
            body_rows.append(merge_chk)

        return ft.Container(
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=12,
            content=ft.Column(
                controls=body_rows,
                spacing=8,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

    def _build_param_widget(self, step: dict[str, Any], spec: dict[str, Any]) -> ft.Control:
        pname = spec["name"]
        label = spec["label"]
        ctrl = spec["control"]
        desc = spec.get("description") or ""
        params = step.setdefault("params", {})
        cur_val = params.get(pname, spec.get("default"))

        if ctrl == "switch":
            return ft.Row(
                controls=[
                    workspace_switch(
                        label=label,
                        value=bool(cur_val),
                        tooltip=desc,
                        on_change=lambda ev, st=step, sp=spec: self._set_param(st, sp, bool(ev.control.value)),
                    )
                ],
                tight=True,
                spacing=0,
            )

        if ctrl == "select":
            opts = list(spec.get("options") or [])
            str_val = str(cur_val if cur_val is not None else "")
            if opts and str_val not in {k for k, _ in opts}:
                str_val = opts[0][0]
                params[pname] = coerce_step_param_value(spec, str_val)
            return workspace_dropdown(
                label=label,
                width=192,
                dense=True,
                value=str_val,
                options=[ft.dropdown.Option(key=k, text=txt) for k, txt in opts],
                on_select=lambda ev, st=step, sp=spec: self._set_param(st, sp, ev.control.value, rerender_if_mode=(pname in ("pdf_action", "video_edit_mode", "audio_edit_mode"))),
            )

        if ctrl == "file":
            tf = workspace_text_field(
                label=label,
                value=str(cur_val or ""),
                width=210,
                dense=True,
                tooltip=desc,
                on_change=lambda ev, st=step, sp=spec: self._set_param(st, sp, ev.control.value),
            )

            async def _pick_sec(_e=None, target_tf=tf, st=step, sp=spec) -> None:
                picked = await pick_files(self._page, dialog_title=f"选择{label}", allow_multiple=False)
                if picked and getattr(picked[0], "path", None):
                    target_tf.value = picked[0].path
                    self._set_param(st, sp, picked[0].path)
                    self._safe_update()

            return ft.Row(
                controls=[
                    tf,
                    ft.OutlinedButton(
                        "浏览",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=lambda _: self._page.run_task(_pick_sec) if self._page else None,
                    ),
                ],
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

        width = 136 if ctrl in ("int", "float") else 200
        disp_val = "" if cur_val is None else str(cur_val)
        return workspace_text_field(
            label=label,
            value=disp_val,
            width=width,
            dense=True,
            tooltip=desc,
            on_change=lambda ev, st=step, sp=spec: self._set_param(st, sp, ev.control.value),
        )

    def _set_param(self, step: dict[str, Any], spec: dict[str, Any], raw_val: Any, *, rerender_if_mode: bool = False) -> None:
        pname = spec["name"]
        params = step.setdefault("params", {})
        try:
            if isinstance(raw_val, str) and not raw_val.strip() and not spec.get("required") and spec["control"] != "select":
                params.pop(pname, None)
            else:
                params[pname] = coerce_step_param_value(spec, raw_val)
        except ValueError:
            return
        if rerender_if_mode:
            self._render_steps()
        self._notify_changed()
        self._safe_update()

    def _on_toggle_merge(self, step: dict[str, Any], val: bool) -> None:
        step["batch_merge"] = val
        self._notify_changed()
        self._safe_update()

    def _move_step(self, idx: int, delta: int) -> None:
        new_idx = idx + delta
        if 0 <= idx < len(self.steps) and 0 <= new_idx < len(self.steps):
            self.steps[idx], self.steps[new_idx] = self.steps[new_idx], self.steps[idx]
            self._expanded_more.clear()
            self._render_steps()
            self._notify_changed()
            self._safe_update()

    def _remove_step(self, idx: int) -> None:
        if 0 <= idx < len(self.steps):
            self.steps.pop(idx)
            self._expanded_more.clear()
            self._render_steps()
            self._notify_changed()
            self._safe_update()

    def add_or_replace_tool(self, tool_id: str, *, replace_index: Optional[int] = None) -> None:
        cat_info = self._catalog_by_id.get(tool_id)
        default_params = copy.deepcopy(cat_info["default_params"]) if cat_info else {}
        new_step: dict[str, Any] = {"tool_id": tool_id, "params": default_params}
        if tool_id in ("image.puzzle.merge", "video.ts_merge") or (
            tool_id == "others.pdf_tool" and default_params.get("pdf_action") in ("images_to_pdf", "merge")
        ):
            new_step["batch_merge"] = True

        if replace_index is not None and 0 <= replace_index < len(self.steps):
            self.steps[replace_index] = new_step
        else:
            self.steps.append(new_step)
        self._render_steps()
        self._notify_changed()
        self._safe_update()

    def _open_tool_picker_dialog(self, *, replace_index: Optional[int] = None) -> None:
        if not self._page:
            return
        state = {"cat": "all", "query": ""}

        search_tf = workspace_text_field(
            label="搜索工具名称或功能",
            hint_text="例如：压缩、格式、水印、超分、抠图、静音切除、字幕、PDF、重命名…",
            dense=True,
            autofocus=True,
        )
        cat_row = ft.Row(spacing=6, run_spacing=6, wrap=True)
        list_col = ft.Column(
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        cats = [
            ("all", "全部工具"),
            ("image", "图片处理"),
            ("video", "视频处理"),
            ("audio", "音频处理"),
            ("others", "文档与文件"),
        ]

        def _pick(tid: str) -> None:
            self._page.pop_dialog()
            self.add_or_replace_tool(tid, replace_index=replace_index)

        def _render_picker() -> None:
            cat_btns: list[ft.Control] = []
            for c_key, c_lbl in cats:
                is_sel = state["cat"] == c_key
                cat_btns.append(
                    ft.FilledTonalButton(c_lbl, on_click=lambda _, k=c_key: _set_cat(k))
                    if is_sel
                    else ft.OutlinedButton(c_lbl, on_click=lambda _, k=c_key: _set_cat(k))
                )
            cat_row.controls = cat_btns

            q = state["query"].strip().lower()
            filtered = [
                c for c in self._catalog
                if (state["cat"] in ("all", c["category_key"]) or (state["cat"] == "others" and c["category_key"] in ("others", "dev")))
                and (
                    not q
                    or q in c["name"].lower()
                    or q in c["summary"].lower()
                    or q in c["tool_id"].lower()
                    or q in c["category_label"].lower()
                )
            ]

            if not filtered:
                list_col.controls = [
                    ft.Container(
                        padding=24,
                        alignment=ft.Alignment.CENTER,
                        content=ft.Text("未找到匹配的工具，请尝试更换搜索词或切换上方分类", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    )
                ]
                return

            cards: list[ft.Control] = []
            for item in filtered:
                tid = item["tool_id"]
                tone = _CATEGORY_TONES.get(item["category_key"], "neutral")
                cards.append(
                    ft.Container(
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                        ink=True,
                        on_click=lambda _, target_id=tid: _pick(target_id),
                        content=ft.Row(
                            controls=[
                                ft.Column(
                                    controls=[
                                        ft.Row(
                                            [
                                                status_pill(item["category_label"], tone=tone),
                                                ft.Text(item["name"], size=13, weight=ft.FontWeight.W_600),
                                            ],
                                            spacing=6,
                                            wrap=True,
                                        ),
                                        ft.Text(
                                            item["summary"] + (f" · {item['notes']}" if item["notes"] else ""),
                                            size=11,
                                            color=ft.Colors.ON_SURFACE_VARIANT,
                                            max_lines=2,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                    ],
                                    spacing=3,
                                    tight=True,
                                    expand=True,
                                ),
                                ft.FilledTonalButton(
                                    "选用此工具" if replace_index is not None else "添加此步",
                                    icon=ft.Icons.CHECK_ROUNDED if replace_index is not None else ft.Icons.ADD_ROUNDED,
                                    on_click=lambda _, target_id=tid: _pick(target_id),
                                ),
                            ],
                            spacing=10,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            list_col.controls = cards

        def _set_cat(k: str) -> None:
            state["cat"] = k
            _render_picker()
            self._safe_update(dlg)

        def _on_q_change(_e=None) -> None:
            state["query"] = search_tf.value or ""
            _render_picker()
            self._safe_update(dlg)

        search_tf.on_change = _on_q_change
        _render_picker()

        title_str = f"更换第 {(replace_index or 0) + 1} 步的处理工具" if replace_index is not None else "选择要加入流水线的处理工具"
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text(title_str, size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=680,
                height=470,
                content=ft.Column(
                    controls=[search_tf, cat_row, ft.Divider(height=1), list_col],
                    spacing=8,
                    expand=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._page.pop_dialog()),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._page.show_dialog(dlg)

    def _open_save_preset_dialog(self, _e=None) -> None:
        if not self._page:
            return
        if not self.steps:
            self._emit_toast("请先添加至少 1 个处理步骤再保存预设", error=True)
            return

        cur_name = str(self.preset_dropdown.value or "")
        presets = self.workflow_service.list_presets()
        cur_preset = next((p for p in presets if p["name"] == cur_name), None)
        default_name = "" if (cur_preset and cur_preset.get("builtin")) else cur_name

        name_tf = workspace_text_field(
            label="预设名称",
            hint_text="例如：电商主图压缩加水印 / 桌面截图转 WebP",
            value=default_name,
            autofocus=True,
        )
        desc_tf = workspace_text_field(
            label="流程说明（选填，留空自动按步骤生成）",
            value=describe_workflow_steps(self.steps),
        )

        def _do_save(_ev=None) -> None:
            pname = (name_tf.value or "").strip()
            if not pname:
                self._emit_toast("请输入预设名称", error=True)
                return
            try:
                self.workflow_service.save_preset(pname, (desc_tf.value or "").strip(), copy.deepcopy(self.steps))
                self._page.pop_dialog()
                self._refresh_preset_dropdown_options(selected_name=pname)
                self._emit_toast(f"已保存工作流预设：{pname}")
                if self._on_preset_saved:
                    self._on_preset_saved(pname)
                self._safe_update()
            except Exception as exc:
                self._emit_toast(f"保存失败：{exc}", error=True)

        name_tf.on_submit = _do_save
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("保存为可复用工作流预设", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=440,
                content=ft.Column(
                    controls=[
                        ft.Text("保存后可在「工具流水线」与「目录监控」中随时一键选用。", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        name_tf,
                        desc_tf,
                    ],
                    spacing=10,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._page.pop_dialog()),
                ft.FilledButton("保存预设", icon=ft.Icons.SAVE_OUTLINED, on_click=_do_save),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._page.show_dialog(dlg)


def open_visual_workflow_editor_dialog(
    page: ft.Page,
    workflow_service: WorkflowService,
    *,
    initial_preset_name: str = "",
    on_saved: Optional[Callable[[str], None]] = None,
) -> None:
    """在任意视图（如『目录监控』）中打开可视化工具流水线配置弹窗。"""
    if not page:
        return
    builder = VisualPipelineBuilder(
        page,
        workflow_service,
        initial_preset_name=initial_preset_name,
        on_preset_saved=on_saved,
    )
    dlg = ft.AlertDialog(
        modal=True,
        title=ft.Row(
            controls=[
                ft.Icon(ft.Icons.ACCOUNT_TREE_OUTLINED, size=20, color=ft.Colors.PRIMARY),
                ft.Text("可视化配置流水线预设", size=16, weight=ft.FontWeight.W_600),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        content=ft.Container(width=780, height=520, content=builder),
        actions=[
            ft.TextButton("完成关闭", on_click=lambda _: page.pop_dialog()),
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )
    page.show_dialog(dlg)


class WorkflowView(ft.Container):
    """可视化工具流水线批处理视图类。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )

        self.workflow_service = WorkflowService(config_service)
        self.selected_files: list[Path] = []
        self.last_output_files: list[Path] = []
        self.is_running: bool = False
        self._default_output_dir = self.config_service.get_output_dir() / "workflow"
        self._build_ui()

    @property
    def steps(self) -> list[dict[str, Any]]:
        return self.builder.steps

    def _build_ui(self) -> None:
        header = tool_header(
            "工具流水线",
            "通过可视化步骤卡片自由串联图片、视频、音频与文档工具，一键批量自动化处理",
            self._on_back_click,
        )

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择或拖入待处理文件",
            empty_hint="点击选择多个文件，或直接将图片、视频、音频、文档拖入此处",
            empty_icon=ft.Icons.UPLOAD_FILE_OUTLINED,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择输入文件", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        self.output_dir_input = workspace_text_field(
            label="输出目录",
            value=str(self._default_output_dir),
            expand=True,
            dense=True,
        )
        self.status_banner_txt = ft.Text("就绪：在右侧编排好处理步骤、左侧添加文件后点击右下角「运行流水线」", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.result_files_col = ft.Column(spacing=4, tight=True)
        self.result_box = ft.Container(
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=10,
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.TASK_ALT_ROUNDED, size=16, color=ft.Colors.PRIMARY),
                            ft.Container(content=self.status_banner_txt, expand=True),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.result_files_col,
                ],
                spacing=6,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        left_col = ft.Column(
            controls=[
                ft.Row(
                    [
                        ft.Button("选择输入文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_select_files),
                        ft.TextButton("清空列表", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                    ],
                    spacing=PADDING_SMALL,
                ),
                ft.Container(
                    content=self.file_list_view,
                    expand=True,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                    padding=PADDING_SMALL,
                ),
                ft.Row(
                    [
                        self.output_dir_input,
                        ft.IconButton(icon=ft.Icons.FOLDER_OPEN, tooltip="选择输出目录", on_click=self._on_browse_dir),
                        ft.OutlinedButton(
                            "打开输出目录",
                            icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                            on_click=self._on_open_output_dir,
                        ),
                    ],
                    spacing=4,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.result_box,
            ],
            expand=True,
            spacing=PADDING_SMALL,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.builder = VisualPipelineBuilder(
            self._page,
            self.workflow_service,
            on_change=self._sync_action_state,
            on_toast=lambda msg, err: self._show_snackbar(msg, ft.Colors.ERROR if err else ft.Colors.GREEN),
        )

        right_panel = workspace_panel(
            self.builder,
            expand=True,
        )

        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.run_btn = ft.FilledButton(
            "运行流水线",
            icon=ft.Icons.PLAY_ARROW_ROUNDED,
            on_click=self._on_run_click,
            disabled=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.38,
                    min_ratio=0.28,
                    max_ratio=0.60,
                ),
                pinned_action_bar(self.file_count_text, [self.run_btn], self.progress_bar),
            ],
            expand=True,
            spacing=10,
        )
        self._sync_action_state()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _sync_action_state(self) -> None:
        n_files = len(self.selected_files)
        n_steps = len(self.builder.steps)
        if n_files == 0:
            self.file_count_text.value = f"未选择输入文件 · 右侧已编排 {n_steps} 个步骤"
        else:
            self.file_count_text.value = f"待处理 {n_files} 个文件 · 将依次执行 {n_steps} 个步骤"
        self.run_btn.disabled = (n_files == 0) or (n_steps == 0) or self.is_running

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in valid:
            rp = str(p.resolve())
            if rp not in existing:
                self.selected_files.append(p)
                existing.add(rp)
        self._refresh_file_list()
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择流水线输入文件", allow_multiple=True)
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self._refresh_file_list()
        self._safe_update()

    def _refresh_file_list(self) -> None:
        controls: list[ft.Control] = []
        for idx, p in enumerate(self.selected_files):
            sz = format_file_size(p.stat().st_size) if p.exists() else "-"
            controls.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.INSERT_DRIVE_FILE_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                            ft.Column(
                                [
                                    ft.Text(p.name, size=13, weight=ft.FontWeight.W_500, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(sz, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE_ROUNDED,
                                icon_size=16,
                                on_click=lambda _e, i=idx: (
                                    self.selected_files.pop(i),
                                    self._refresh_file_list(),
                                    self._safe_update(),
                                ),
                            ),
                        ],
                        spacing=6,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                )
            )
        self.file_list_view.set_items(controls)
        self._sync_action_state()

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    def _on_open_output_dir(self, _e=None) -> None:
        out_dir = Path(self.output_dir_input.value or str(self._default_output_dir))
        out_dir.mkdir(parents=True, exist_ok=True)
        reveal_in_file_manager(out_dir)

    async def _on_run_click(self, e=None) -> None:
        if self.is_running or not self.selected_files or not self.builder.steps:
            return
        self.is_running = True
        self._sync_action_state()
        self.progress_bar.visible = True
        self.progress_bar.value = 0.02
        self.result_files_col.controls = []
        self.status_banner_txt.value = "正在启动流水线…"
        self.status_banner_txt.color = ft.Colors.PRIMARY
        self._safe_update()
        try:
            steps_snapshot = copy.deepcopy(self.builder.steps)
            out_dir = Path(self.output_dir_input.value or str(self._default_output_dir))

            def on_prog(pct: float, msg: str) -> None:
                self.progress_bar.value = max(0.02, min(1.0, float(pct)))
                self.status_banner_txt.value = msg
                self._safe_update()

            res = await asyncio.to_thread(
                self.workflow_service.run_workflow,
                steps_snapshot,
                list(self.selected_files),
                output_dir=out_dir,
                progress_callback=on_prog,
            )
            self.progress_bar.value = 1.0
            out_paths = [Path(p) for p in (res.get("output_files") or [])]
            self.last_output_files = out_paths
            self.status_banner_txt.value = f"处理完成：共执行 {res.get('steps_executed', len(steps_snapshot))} 个步骤，生成 {len(out_paths)} 个结果文件"
            self.status_banner_txt.color = ft.Colors.GREEN

            out_rows: list[ft.Control] = []
            for op in out_paths[:6]:
                sz = format_file_size(op.stat().st_size) if op.is_file() else ""
                out_rows.append(
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED, size=14, color=ft.Colors.GREEN),
                            ft.Text(f"{op.name} ({sz})" if sz else op.name, size=11, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.TextButton("定位文件", on_click=lambda _, fp=op: reveal_in_file_manager(fp)),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    )
                )
            if len(out_paths) > 6:
                out_rows.append(ft.Text(f"其余 {len(out_paths) - 6} 个文件已保存至输出目录", size=11, color=ft.Colors.ON_SURFACE_VARIANT))
            self.result_files_col.controls = out_rows
            self._show_snackbar(f"流水线执行完成（共输出 {len(out_paths)} 个文件）", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"流水线执行失败: {exc}")
            self.status_banner_txt.value = f"执行未完成：{exc}"
            self.status_banner_txt.color = ft.Colors.ERROR
            self._show_snackbar(f"执行失败: {exc}", ft.Colors.ERROR)
        finally:
            self.is_running = False
            self._sync_action_state()
            self._safe_update()

    def _show_snackbar(self, message: str, color: str = None) -> None:
        if self._page:
            self._page.show_dialog(
                ft.SnackBar(content=ft.Text(message, color=ft.Colors.WHITE if color else None), bgcolor=color, duration=2500)
            )

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.selected_files.clear()
        self.builder.steps.clear()
        self.on_back = None
        self.content = None
