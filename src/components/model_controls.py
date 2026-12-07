"""Task-scoped model preparation for desktop tools."""

import asyncio
from functools import wraps

import flet as ft

from constants import model_config
from services.model_store import ACTIVE_DOWNLOAD_STATES, get_model_store


def _first(view, *names):
    return next((getattr(view, name) for name in names if getattr(view, name, None) is not None), None)


def _model_ids(view):
    family = view.model_family
    if family == "id_photo":
        return [f"background:{view.current_bg_model_key}", f"face:{model_config.DEFAULT_FACE_DETECTION_MODEL_KEY}"]
    if family == "inpaint":
        return [] if view.process_mode == "mask" else [f"inpaint:{model_config.DEFAULT_SUBTITLE_REMOVE_MODEL_KEY}"]
    if family == "tts" and getattr(view, "tts_engine", "local") == "edge":
        return []
    if family == "face" and getattr(view, "detect_mode", "ai") != "ai":
        return []
    if family == "vad" and getattr(view, "detect_mode", "ffmpeg") != "vad":
        return []
    selector = _first(view, "model_dropdown", "model_selector")
    key = selector.value if selector else view.current_model_key
    if family == "enhance" and key == "anime4k_fast":
        return []
    if family != "speech":
        return [f"{family}:{key}"]
    ids = [f"{view.current_engine}:{key}"]
    if view.use_vad:
        ids.append(f"vad:{model_config.DEFAULT_VAD_MODEL_KEY}")
    if view.use_vocal_separation:
        ids.append(f"vocal:{view.current_vocal_model_key}")
    if view.use_punctuation:
        ids.append(f"punctuation:{model_config.DEFAULT_PUNCTUATION_MODEL_KEY}")
    return ids


def model_action(process):
    """A click owns the download, load and inference until its worker returns."""
    @wraps(process)
    async def run(view, *args):
        if view._model_task_active or view._disposed or not view._attached or not view.has_input():
            return
        view._model_task_active = True
        view._left_tool = False
        button = view._action_button
        button.disabled = True
        selectors = [(c, c.disabled) for c in view._model_selectors]
        for control, _ in selectors:
            control.disabled = True
        try:
            ids = _model_ids(view)
            view._task_ids = set(ids)
            new_selection = set(ids) != view._resident_ids
            if new_selection:
                view.release_models()
            store = get_model_store(view.config_service)
            missing = [store.catalog[key] for key in ids
                       if not all(r.existing() for r in store.catalog[key].resources)]
            if missing:
                if not await view.confirm_download(missing):
                    return
                for spec in missing:
                    if view._left_tool:
                        return
                    job = store.start(spec.id)
                    while job.state in ACTIVE_DOWNLOAD_STATES:
                        if view._left_tool:
                            return
                        view.show_model_progress(f"下载 {spec.name} · {job.message}")
                        await asyncio.sleep(0.25)
                    if job.state != "complete":
                        raise RuntimeError(job.message)
            if view._left_tool:
                return
            view._resident_ids = set(ids)
            async def process_with_models():
                if ids:
                    if new_selection:
                        view.show_model_progress("正在准备模型…")
                    await view.prepare_models()
                if not view._left_tool:
                    await process(view, *args)

            # Cancelling an asyncio waiter does not stop a native inference thread.
            worker = asyncio.create_task(process_with_models())
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                view._left_tool = True
                if hasattr(view, "should_cancel"):
                    view.should_cancel = True
                await worker
                raise
        except Exception as exc:
            view.release_models()
            if not view._left_tool:
                view._page.show_dialog(ft.SnackBar(ft.Text(f"处理失败：{exc}")))
        finally:
            view._task_ids = set()
            view._model_task_active = False
            for control, was_disabled in selectors:
                control.disabled = was_disabled
            if view._dispose_pending:
                view.cleanup()
            elif view._left_tool:
                view.release_models()
            if not view._disposed:
                button.disabled = not view.has_input()
                cur_prog = view.progress_text.value or ""
                if cur_prog == "正在准备模型…" or cur_prog.startswith(("下载 ", "正在加载模型")):
                    view.progress_text.visible = False
                    view.progress_bar.visible = False
                view._page.update()
    return run


class ModelToolView(ft.Container):
    _attached = True
    _model_task_active = False
    _left_tool = False
    _dispose_pending = False
    _disposed = False

    def has_input(self):
        if self.model_family == "tts":
            return bool((self.text_input.value or "").strip())
        return bool(self.selected_files)

    def show_model_progress(self, message):
        already_visible = bool(self.progress_text.visible and self.progress_bar.visible and self.progress_bar.value is None)
        self.progress_text.value = message
        self.progress_text.visible = self.progress_bar.visible = True
        self.progress_bar.value = None
        if hasattr(self, "progress_container"):
            self.progress_container.visible = True
        if already_visible:
            try:
                if self.progress_text.page is not None:
                    self._page.update(self.progress_text)
                    return
            except Exception:
                pass
        self._page.update()

    async def confirm_download(self, specs):
        answer = asyncio.get_running_loop().create_future()

        async def choose(event):
            if not answer.done():
                answer.set_result(event.control.data is True)
            self._page.pop_dialog()

        def dismissed(_):
            if not answer.done():
                answer.set_result(False)

        dialog = ft.AlertDialog(
            title=ft.Text("首次处理需要下载模型"),
            content=ft.Text("\n".join(f"{s.name} · 约 {s.size_mb} MB" for s in specs)),
            actions=[ft.TextButton("取消", on_click=choose),
                     ft.FilledButton("下载并继续", data=True, on_click=choose)],
            on_dismiss=dismissed,
        )
        self._download_answer = answer
        self._page.show_dialog(dialog)
        try:
            return await answer
        finally:
            self._download_answer = None

    async def prepare_models(self):
        """Some tools already initialize their service inside the inference worker."""

    def release_models(self):
        if self._resident_ids:
            self._release_sessions()
            self._resident_ids.clear()

    def did_mount(self):
        self._attached = True

    def will_unmount(self):
        self._attached = False
        self._left_tool = True
        answer = getattr(self, "_download_answer", None)
        if answer is not None and not answer.done():
            answer.set_result(False)
            self._page.pop_dialog()
        if not self._model_task_active:
            self.release_models()

    def cleanup(self):
        self.will_unmount()
        if self._model_task_active:
            self._dispose_pending = True
            if hasattr(self, "should_cancel"):
                self.should_cancel = True
            return
        if not self._disposed:
            self._disposed = True
            self.release_models()
            self._dispose_tool()


def attach_model_management(view, family):
    view.model_family = family
    view._resident_ids = set()
    view._task_ids = set()
    view._action_button = _first(view, "process_button", "process_btn", "generate_button", "recognize_button")
    if view._action_button is None:  # FFmpeg installation screen
        return
    if isinstance(view._action_button, ft.Container):
        view._action_button = view._action_button.content
    view._model_selectors = [getattr(view, name) for name in (
        "model_dropdown", "model_selector", "bg_model_selector", "engine_selector", "language_dropdown", "task_dropdown", "process_mode_radio",
        "vad_checkbox", "vocal_checkbox", "punctuation_checkbox", "vocal_model_dropdown",
    ) if hasattr(view, name)]

    get_model_store(view.config_service).register_runtime(view)
