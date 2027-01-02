"""Regression coverage for UI actions that produce local files or previews."""
import asyncio
import base64
import io
import tempfile
import subprocess
import sys
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import flet as ft
from PIL import Image

from services.image_service import ImageService
from components.custom_title_bar import CustomTitleBar
from components.app_theme import build_app_theme
from components.workspace_ui import tool_grid_index
from components.tool_search import ToolInfo, ToolSearchDialog
from views.dev_tools.base64_to_image_view import Base64ToImageView
from views.dev_tools.color_tool_view import ColorToolView
from views.image.qrcode_view import QRCodeGeneratorView
from views.image.puzzle.split_view import ImagePuzzleSplitView
from views.image.puzzle.merge_view import ImagePuzzleMergeView
from views.image.color_space_view import ColorSpaceView
from views.image.info_view import ImageInfoView
from views.image.gif_adjustment_view import GifAdjustmentView
from views.image.search_view import ImageSearchView
from views.image.remove_exif_view import ImageRemoveExifView
from views.image.to_base64_view import ImageToBase64View
from views.image.watermark_view import ImageWatermarkView
from views.media.subtitle_remove_view import SubtitleRemoveView
from views.settings_view import SettingsView
from views.main_view import MainView
from views.others.icp_query_view import ICPQueryView
from views.others.windows_update_view import WindowsUpdateView


class TestPage:
    __test__ = False
    on_window_event = None
    def __init__(self):
        self.window = ft.Window()

    def update(self):
        pass

    def show_dialog(self, dialog):
        self.last_dialog = dialog

    def pop_dialog(self):
        self.last_dialog = None

    def run_task(self, task, *args):
        return asyncio.run(task(*args))


class _TestConfig:
    def __init__(self, directory):
        self.directory = directory

    def get_output_dir(self):
        return self.directory

    def get_temp_dir(self):
        return self.directory

    def get_data_dir(self):
        return self.directory

    def get_models_dir(self):
        return self.get_data_dir() / "models"

    def get_config_value(self, key, default=None):
        return default


class UIWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.page = TestPage()
        self.config = _TestConfig(self.directory)
        self.image_service = ImageService(self.config)
        self.image_path = self.directory / "sample.jpg"
        exif = Image.Exif()
        exif[270] = "test metadata"
        Image.new("RGB", (80, 60), "steelblue").save(self.image_path, exif=exif)
        update_patch = patch.object(ft.Control, "update", lambda self: None)
        update_patch.start()
        self.addCleanup(update_patch.stop)

    def test_remove_exif_creates_clean_copy(self):
        view = ImageRemoveExifView(self.page, self.config, self.image_service)
        view.add_files([self.image_path])
        view._on_process(None)
        output = self.directory / "sample_no_exif.jpg"
        with Image.open(self.image_path) as original, Image.open(output) as result:
            self.assertTrue(original.getexif())
            self.assertFalse(result.getexif())
            self.assertEqual(result.size, (80, 60))
        self.assertIn("成功 1/1", view.progress_text.value)

    def _gif_view(self):
        frames = [Image.new("RGB", (60, 40), color) for color in ["red", "green", "blue", "yellow"]]
        path = self.directory / "animated.gif"
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=100, loop=0)
        for frame in frames:
            frame.close()
        view = GifAdjustmentView(self.page, self.config, self.image_service)
        # Cover extraction is separately checked in the native UI; avoid nesting
        # the fake page's asyncio.run() when the delayed preview fires.
        view._update_cover_preview = lambda *args: None
        view.add_files([path])
        return view, path

    def test_gif_adjustments_export_and_restore_controls(self):
        view, path = self._gif_view()
        view.trim_start_field.value, view.trim_end_field.value = "2", "4"
        view.speed_slider.value = 2
        view.reverse_checkbox.value = True
        view._on_process(None)
        output = path.with_stem("animated_adjusted")
        with Image.open(output) as result:
            self.assertEqual(result.n_frames, 3)
            self.assertEqual(result.size, (60, 40))
            self.assertEqual(result.info["duration"], 50)
        self.assertFalse(view.is_processing)
        self.assertFalse(view.select_file_button.disabled)
        self.assertFalse(view.process_button.content.disabled)
        self.assertEqual(view.progress_text.value, "导出完成")
        view.output_mode_radio.value = "custom"
        view._on_output_mode_change(None)
        self.assertTrue(view.custom_output_row.visible)
        self.assertFalse(view.custom_output_field.disabled)

    def test_static_gif_does_not_replace_loaded_animation(self):
        view, path = self._gif_view()
        original_id = view.current_file_id
        static = self.directory / "static.gif"
        Image.new("RGB", (60, 40), "red").save(static)
        view.add_files([static])
        self.assertEqual(view.selected_file, path)
        self.assertEqual(view.current_file_id, original_id)
        self.assertIn("不是动态 GIF", self.page.last_dialog.content.value)

    def test_image_search_url_runs_in_one_action(self):
        view = ImageSearchView(self.page)
        view.source_mode.value = "url"
        view._on_source_change(None)
        view._set_query_image("https://example.test/old.png", local=False)
        view.url_input.value = "not-a-link"
        view._on_url_change(None)
        self.assertTrue(view.search_btn.disabled)
        self.assertFalse(view.image_preview.visible)
        self.assertTrue(view.query_placeholder.visible)
        view.url_input.value = "https://example.test/query.png"
        view._on_url_change(None)
        self.assertFalse(view.search_btn.disabled)
        view.search_service = SimpleNamespace(
            upload_image=AsyncMock(return_value={"image_url": "https://example.test/uploaded.png"}),
            is_upload_success=lambda result: True,
            search_similar_images=AsyncMock(return_value={"items": [
                {"title": "test result", "thumbUrl": str(self.image_path), "width": 80, "height": 60}],
                "has_more": False}))
        view._start_search()
        view.search_service.upload_image.assert_awaited_once_with("https://example.test/query.png")
        self.assertEqual(view.result_count_text.value, "本页 1 条结果")
        self.assertEqual(view.results_container.scroll, ft.ScrollMode.AUTO)
        self.assertFalse(view.pagination_row.visible)
        self.assertFalse(view.is_searching)
        self.assertFalse(view.url_input.disabled)

    def test_image_search_selection_clears_stale_results(self):
        view = ImageSearchView(self.page)
        view.current_image_url, view.current_page = "old upload", 3
        view._display_results({"items": [{"title": "old"}], "has_more": True})
        view.add_files([self.image_path])
        self.assertIsNone(view.current_image_url)
        self.assertEqual(view.current_page, 1)
        self.assertFalse(view.pagination_row.visible)
        self.assertIsNone(view.results_container.scroll)
        view._clear_query()
        self.assertIsNone(view.current_image_path)
        self.assertTrue(view.query_placeholder.visible)
        self.assertTrue(view.search_btn.disabled)
        view.is_searching = True
        view.add_files([self.image_path])
        self.assertIsNone(view.current_image_path)

    def test_image_search_failure_reenables_inputs(self):
        view = ImageSearchView(self.page)
        view.add_files([self.image_path])
        view.search_service = SimpleNamespace(upload_image=AsyncMock(side_effect=RuntimeError("offline")))
        with patch("views.image.search_view.logger.exception"):
            asyncio.run(view._perform_search())
        self.assertFalse(view.is_searching)
        self.assertFalse(view.upload_local_btn.disabled)
        self.assertFalse(view.source_mode.disabled)
        self.assertFalse(view.search_btn.disabled)
        self.assertFalse(view.pagination_row.visible)

    def test_empty_search_page_keeps_previous_page_available(self):
        view = ImageSearchView(self.page)
        view.add_files([self.image_path])
        view.current_image_url = "https://example.test/uploaded"
        view._display_results({"items": [{"title": "first"}], "has_more": True})
        view.search_service = SimpleNamespace(search_similar_images=AsyncMock(
            side_effect=[{"items": [], "has_more": False}, {"items": [{"title": "first"}], "has_more": True}]))
        asyncio.run(view._go_to_next_page())
        self.assertEqual(view.current_page, 2)
        self.assertTrue(view.pagination_row.visible)
        self.assertFalse(view.page_prev_btn.disabled)
        self.assertTrue(view.page_next_btn.disabled)
        asyncio.run(view._go_to_prev_page())
        self.assertEqual(view.current_page, 1)
        self.assertFalse(view.is_searching)

    def test_color_picker_maps_resized_canvas_and_ignores_letterboxing(self):
        view = ColorToolView(self.page)
        view.current_image = Image.new("RGB", (80, 60), "red")
        view.current_image.paste("blue", (40, 0, 80, 60))
        self.addCleanup(view.current_image.close)
        for width, height in [(200, 300), (800, 300)]:
            view._on_picker_size_change(SimpleNamespace(width=width, height=height))
            for fraction, expected in [(0.25, "#FF0000"), (0.75, "#0000FF")]:
                view._on_image_click(SimpleNamespace(local_position=SimpleNamespace(
                    x=view.img_display_x + fraction * view.img_display_width,
                    y=view.img_display_y + view.img_display_height / 2,
                )))
                self.assertEqual(view.current_color, expected)
            view._on_image_click(SimpleNamespace(local_position=SimpleNamespace(x=1, y=1)))
            self.assertEqual(view.current_color, "#0000FF")

    def test_short_video_job_flushes_final_progress(self):
        view = SimpleNamespace(
            _page=self.page, _process_output_dir=None, _left_tool=False, process_mode="mask", selected_files=[],
            progress_bar=ft.ProgressBar(value=0), progress_text=ft.Text("处理中"),
            process_btn=ft.Container(ft.Button(disabled=True)), is_processing=True,
        )
        view._update_process_button_state = lambda: setattr(view.process_btn.content, "disabled", False)

        async def finish_before_polling(work):
            view._pending_progress = (1.0, "处理完成！")

        with patch("asyncio.to_thread", side_effect=finish_before_polling):
            asyncio.run(SubtitleRemoveView._async_process(view))
        self.assertEqual(view.progress_text.value, "处理完成！")
        self.assertEqual(view.progress_bar.value, 1.0)
        self.assertFalse(view.is_processing)
        self.assertFalse(view.process_btn.content.disabled)

    def test_video_mask_mode_enables_after_adding_files_without_model(self):
        view = SimpleNamespace(
            _page=self.page, selected_files=[self.image_path], file_regions={},
            file_list_view=ft.Column(), process_btn=ft.Container(ft.Button(disabled=True)),
            subtitle_service=SimpleNamespace(is_model_loaded=lambda: False),
            process_mode="mask", is_processing=False,
        )
        view._update_process_button_state = lambda: SubtitleRemoveView._update_process_button_state(view)
        SubtitleRemoveView._update_file_list(view)
        self.assertFalse(view.process_btn.content.disabled)
        view.is_processing = True
        view._update_process_button_state()
        self.assertTrue(view.process_btn.content.disabled)
        view.is_processing = False
        view.process_mode = "ai"
        view._update_process_button_state()
        self.assertFalse(view.process_btn.content.disabled)

    def test_base64_round_trip_and_invalid_input(self):
        encoder = ImageToBase64View(self.page, self.config, self.image_service)
        encoder.add_files([self.image_path])
        encoder.format_radio.value = "data_uri"
        encoder._on_convert(None)
        self.assertTrue(encoder.copy_button.visible)
        self.assertTrue(encoder.result_text.value.startswith("data:image/jpeg;base64,"))
        decoder = Base64ToImageView(self.page, self.config)
        decoder.base64_input.value = encoder.result_text.value
        decoder._on_decode(None)
        self.assertEqual(decoder.image_data, self.image_path.read_bytes())
        self.assertTrue(decoder.preview_section.visible)
        self.assertEqual(decoder.format_dropdown.value, "jpg")
        decoder.base64_input.value = "not a valid image"
        decoder._on_decode(None)
        self.assertFalse(decoder.preview_section.visible)
        self.assertFalse(decoder.save_section.visible)

    def test_native_drop_targets_follow_responsive_grid_and_reject_gaps(self):
        # Coordinates are relative to the padded category area.
        self.assertEqual(tool_grid_index(940, 808, 20, 20), 0)
        self.assertEqual(tool_grid_index(940, 808, 450, 130), 3)
        self.assertEqual(tool_grid_index(1070, 938, 650, 130), 5)
        self.assertEqual(tool_grid_index(1470, 1338, 700, 130), 6)
        self.assertEqual(tool_grid_index(940, 808, 405, 20), -1)
        self.assertEqual(tool_grid_index(940, 808, 20, 100), -1)

    def test_split_replacing_file_clears_old_preview_and_keeps_tile_export_ready(self):
        view = ImagePuzzleSplitView(self.page, self.config, self.image_service)
        view.add_files([self.image_path])
        self.assertIsInstance(view.original_image_widget.src, str)
        self.assertFalse(view.empty_state_widget.visible)
        view.preview_image = Image.new('RGB', (10, 10))
        self.addCleanup(view.preview_image.close)
        view.preview_image_widget.visible = True
        view.save_button.disabled = False
        second = self.directory / 'second.png'
        Image.new('RGB', (40, 30), 'red').save(second)
        view.add_files([second])
        self.assertIsNone(view.preview_image)
        self.assertFalse(view.preview_image_widget.visible)
        self.assertTrue(view.save_button.disabled)
        view.output_mode.value = 'individual'
        view._on_output_mode_change(None)
        self.assertFalse(view.save_button.disabled)
        self.assertFalse(view.empty_state_widget.visible)

    def test_merge_canvas_follows_add_preview_and_clear(self):
        view = ImagePuzzleMergeView(self.page, self.config, self.image_service)
        self.assertTrue(view.picker.visible)
        self.assertFalse(view.result_actions.visible)
        view.add_files([self.image_path])
        self.assertTrue(view.source_image.visible)
        self.assertTrue(view.preview_button.disabled)
        second = self.directory / "second.png"
        Image.new("RGB", (40, 30), "red").save(second)
        view.add_files([second])
        view._on_generate_preview(None)
        self.assertTrue(view.result_canvas.visible)
        self.assertTrue(Path(view.preview_image_widget.src).is_file())
        self.assertFalse(view.save_button.disabled)
        view._on_clear_files(None)
        self.assertTrue(view.picker.visible)
        self.assertFalse(view.result_canvas.visible)
        self.assertFalse(view.result_actions.visible)

    def test_batch_file_picker_stays_with_queue_across_state_changes(self):
        view = ColorSpaceView(self.page, self.config, self.image_service)
        queue = view.file_list_view._queue_panel
        toolbar = queue._toolbar
        for files in ([], [self.image_path], []):
            view.selected_files = files
            view._update_file_list()
            queue.before_update()
            self.assertIs(queue.controls[0], toolbar)
            self.assertEqual(queue._clear_actions[0].visible, bool(files))
            self.assertTrue(queue._list_slot.expand)
            self.assertIsNone(queue._list_slot.height)
            if not files:
                view.file_list_view.before_update()
                placeholder = view.file_list_view.empty_placeholder()
                self.assertTrue(placeholder.expand)
                self.assertIsNone(placeholder.height)
                self.assertIsNotNone(placeholder.on_click)

    def test_watermark_without_content_previews_source(self):
        view = ImageWatermarkView(self.page, self.config, self.image_service)
        view.add_files([self.image_path])
        self.assertTrue(view.preview_image.visible)
        self.assertEqual(view.preview_image.src, str(self.image_path))
        view.preview_image.src = b'old rendered watermark'
        view._update_preview()
        self.assertEqual(view.preview_image.src, str(self.image_path))

    def test_qr_generation_enables_preview_and_save(self):
        view = QRCodeGeneratorView(self.page, self.config, self.image_service)
        view.content_input.value = "MTools test"
        with patch("views.image.qrcode_view.tempfile.mkdtemp", return_value=str(self.directory)):
            view._on_generate(None)
        self.assertTrue(view.preview_section.visible)
        self.assertTrue(view.save_button.visible)
        self.assertFalse(view.progress_bar.visible)
        with Image.open(view.qr_image_path) as image:
            self.assertGreater(image.width, 0)

    def test_dropped_image_shows_live_watermark_preview(self):
        view = ImageWatermarkView(self.page, self.config, self.image_service)
        view.add_files([self.image_path])
        self.assertTrue(view.preview_section.visible)
        view.watermark_text_field.value = "MTools"
        view.watermark_text_field.on_change(None)
        self.assertTrue(view.preview_image.visible)
        self.assertTrue(view.preview_image.src)

    def test_image_info_provides_web_preview(self):
        self.page.web = True
        view = ImageInfoView(self.page, self.config, self.image_service)
        view.add_files([self.image_path])
        src = view.image_preview.src
        assert src.startswith("data:image/") and ";base64," in src
        preview = base64.b64decode(src.split(",", 1)[1])
        with Image.open(io.BytesIO(preview)) as image:
            self.assertEqual(image.size, (80, 60))
        self.assertTrue(view.image_preview.visible)
        self.assertFalse(view.preview_placeholder.visible)
        self.assertEqual(view.current_info['width'], 80)

    def test_theme_selection_keeps_title_bar_neutral(self):
        class ColorConfig(_TestConfig):
            values = {"theme_color": "#4779BF", "show_weather": False}

            def get_config_value(self, key, default=None):
                return self.values.get(key, default)

            def set_config_value(self, key, value):
                self.values[key] = value
                return True

        config = ColorConfig(self.directory)
        self.page.theme_mode = ft.ThemeMode.LIGHT
        self.page.theme = build_app_theme("#4779BF", "System")
        self.page.dark_theme = build_app_theme("#4779BF", "System", dark=True)
        bar = CustomTitleBar(self.page, config)
        self.page._main_view = SimpleNamespace(title_bar=bar)
        settings = SettingsView(self.page, config)
        settings._build_theme_color_section()
        settings._show_snackbar = lambda *args: None
        settings._on_theme_color_click(SimpleNamespace(control=SimpleNamespace(data="#1F2937")))
        self.assertEqual(bar.bgcolor, ft.Colors.SURFACE_CONTAINER_LOW)
        self.assertEqual(bar.title_text.color, ft.Colors.ON_SURFACE)
        self.assertEqual(self.page.dark_theme.color_scheme_seed, "#1F2937")
        settings._apply_custom_color("#F5F5F5")
        self.assertEqual(self.page.theme.color_scheme_seed, "#F5F5F5")
        self.assertEqual(bar.bgcolor, ft.Colors.SURFACE_CONTAINER_LOW)
        self.assertEqual(bar.theme_icon.icon_color, ft.Colors.ON_SURFACE)
        bar._toggle_theme(None)
        self.assertEqual(self.page.theme_mode, ft.ThemeMode.DARK)
        self.assertEqual(config.get_config_value("theme_mode"), "dark")
        self.page.theme_mode = ft.ThemeMode.SYSTEM
        self.page.platform_brightness = ft.Brightness.DARK
        bar._toggle_theme(None)
        self.assertEqual(self.page.theme_mode, ft.ThemeMode.LIGHT)
        self.assertEqual(config.get_config_value("theme_mode"), "light")
        self.assertEqual(CustomTitleBar(self.page, config).bgcolor, ft.Colors.SURFACE_CONTAINER_LOW)
        with patch("components.custom_title_bar.sys.platform", "win32"):
            windows_bar = CustomTitleBar(self.page, config)
        self.assertEqual(len(windows_bar.window_buttons), 3)
        self.assertTrue(all(button.icon_color == ft.Colors.ON_SURFACE
                            for button in windows_bar.window_buttons))

    def test_startup_import_defers_tool_views_and_model_services(self):
        environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        subprocess.run([
            sys.executable, "-c",
            "import main, sys; "
            "assert not any(name.startswith('views.') for name in sys.modules); "
            "assert 'cv2' not in sys.modules; "
            "assert 'services.speech_recognition_service' not in sys.modules"
        ], env=environment, check=True, capture_output=True, text=True)

    def test_search_filters_and_opens_selected_tool(self):
        opened = []
        tools = [
            ToolInfo("图片压缩", "压缩图片", "图片处理", ["compress"], ft.Icons.IMAGE,
                     lambda: opened.append("image")),
            ToolInfo("音频压缩", "压缩音频", "媒体处理", ["audio"], ft.Icons.AUDIO_FILE,
                     lambda: opened.append("audio")),
        ]
        dialog = ToolSearchDialog(self.page, tools)
        dialog.search_field.value = "audio"
        dialog._on_search_change(SimpleNamespace(control=dialog.search_field))
        self.assertEqual([tool.name for tool in dialog.filtered_tools], ["音频压缩"])
        dialog._on_tool_click(dialog.filtered_tools[0])
        self.assertEqual(opened, ["audio"])

    def test_search_shortcuts_support_control_and_command(self):
        opened = []
        view = SimpleNamespace(_open_search=lambda: opened.append(True))
        for ctrl, meta in [(True, False), (False, True)]:
            MainView._on_keyboard(view, SimpleNamespace(key="K", ctrl=ctrl, meta=meta,
                                                       shift=False, alt=False))
        self.assertEqual(len(opened), 2)

    def test_icp_query_pagination_clear_and_empty_results(self):
        view = ICPQueryView(self.page, self.config)
        view.search_input.value = "example.com"

        async def response(**kwargs):
            self.assertTrue(view.query_button.disabled)
            self.assertTrue(view.clear_button.disabled)
            page_num = kwargs['page_num']
            return {"list": [{"unitName": "测试单位", "domain": "example.com"}],
                    "total": 11, "pageNum": page_num, "pages": 2, "pageSize": 10}

        view.icp_service.query_icp = AsyncMock(side_effect=response)
        asyncio.run(view._on_query_click())
        self.assertFalse(view.query_button.disabled)
        self.assertFalse(view.copy_result_button.disabled)
        self.assertFalse(view.result_empty_state.visible)
        self.assertFalse(view.next_page_btn.disabled)
        asyncio.run(view._on_next_page())
        self.assertEqual(view._page_num_input.value, "2")
        self.assertIn("第 11-11 项", view._page_info_text.value)
        with patch.object(ft.Clipboard, 'set', new_callable=AsyncMock) as copy:
            asyncio.run(view._on_copy_result(None))
            text = copy.call_args.args[0]
            self.assertEqual([len(line.split('\t')) for line in text.splitlines()], [7, 7])
            self.assertTrue(text.splitlines()[1].startswith('11\t'))
        view._on_clear_click()
        self.assertIsNone(view._last_result_data)
        self.assertTrue(view.copy_result_button.disabled)
        self.assertTrue(view.result_empty_state.visible)
        view.search_input.value = "unknown.example"
        view.icp_service.query_icp = AsyncMock(return_value={"list": [], "total": 0})
        asyncio.run(view._on_query_click())
        self.assertEqual(view._page_info_text.value, "未找到匹配记录")
        self.assertTrue(view.next_page_btn.disabled)

    def test_icp_query_error_restores_controls_and_rejects_invalid_pagination(self):
        view = ICPQueryView(self.page, self.config)
        view.search_input.value = "example.com"
        view.icp_service.query_icp = AsyncMock(side_effect=RuntimeError("测试服务错误"))
        view._page_size_input.value = "0"
        asyncio.run(view._on_query_click())
        view.icp_service.query_icp.assert_not_awaited()
        view._page_size_input.value = "10"
        asyncio.run(view._on_query_click())
        self.assertFalse(view.is_querying)
        self.assertFalse(view.search_input.disabled)
        self.assertFalse(view.query_button.disabled)
        self.assertTrue(view.copy_result_button.disabled)
        self.assertIn("请重试", view.result_hint.value)

    def test_year_validation_displays_and_clears_input_error(self):
        field = ft.TextField(value="invalid")
        event = SimpleNamespace(control=field)
        WindowsUpdateView._on_year_change(None, event)
        self.assertEqual(field.error, "请输入有效的年份数字")
        field.value = "9999"
        WindowsUpdateView._on_year_change(None, event)
        self.assertIsNone(field.error)


if __name__ == "__main__":
    unittest.main()
