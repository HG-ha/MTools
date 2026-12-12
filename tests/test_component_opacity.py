"""Opacity preferences must affect backgrounds without dimming content."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import flet as ft

from components.feature_card import FeatureCard
from components.surface import COMPONENT_SURFACES, SurfaceContainer
from constants.app_config import DEFAULT_COMPONENT_OPACITIES
from components.workspace_ui import workspace_panel, workspace_text_field, workspace_dropdown
from services.config_service import ConfigService
from views.settings_view import SettingsView


class ComponentOpacityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_patch = patch.object(ConfigService, '_get_config_dir', return_value=Path(self.tmp.name))
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.config = ConfigService()
        self.page = SimpleNamespace(_surface_config=self.config, update=Mock())

    def update_surface(self, control):
        with patch.object(ft.Control, 'page', new_callable=PropertyMock, return_value=self.page):
            control.before_update()

    def test_independent_preferences_survive_reloading(self):
        self.assertEqual([self.config.get_config_value(key) for key, _ in COMPONENT_SURFACES.values()],
                         [0.45, 0.65, 0.40])
        values = [0.65, 0.8, 0.45]
        for (key, _), value in zip(COMPONENT_SURFACES.values(), values):
            self.assertTrue(self.config.set_config_value(key, value))
        reloaded = ConfigService()
        self.assertEqual([reloaded.get_config_value(key) for key, _ in COMPONENT_SURFACES.values()], values)
        self.assertEqual(reloaded.get_config_value('window_opacity'), 1.0)
        self.page._surface_config = reloaded
        controls = [FeatureCard(ft.Icons.IMAGE, '标题', '说明'),
                    workspace_panel(ft.Text('内容')), workspace_text_field(value='清晰的文字')]
        for control, value in zip(controls, values):
            self.update_surface(control)
            color = control.fill_color if isinstance(control, ft.TextField) else control.bgcolor
            self.assertTrue(color.endswith(f',{value}'), color)
            self.assertEqual(control.opacity, 1.0)

    def test_hover_and_repeated_updates_do_not_accumulate_alpha(self):
        self.config.set_config_value('card_background_opacity', 0.6)
        card = FeatureCard(ft.Icons.IMAGE, '标题', '说明')
        for _ in range(4):
            self.update_surface(card)
            self.assertEqual(card.bgcolor, 'surfacecontainerlow,0.6')
        card.bgcolor = ft.Colors.SURFACE_CONTAINER_HIGH  # Actual hover surface.
        self.update_surface(card)
        self.assertEqual(card.bgcolor, 'surfacecontainerhigh,0.6')
        self.config.set_config_value('card_background_opacity', 1.0)
        self.update_surface(card)
        self.assertEqual(card.bgcolor, ft.Colors.SURFACE_CONTAINER_HIGH)

    def test_transparent_inputs_keep_content_focus_and_menu_follows_opacity(self):
        self.config.set_config_value('input_background_opacity', 0)
        field = workspace_text_field(value='原文')
        selector = workspace_dropdown(options=[ft.DropdownOption('a', '选项')], value='a')
        border = field.border
        for control in (field, selector):
            self.update_surface(control)
            self.assertEqual(control.fill_color, 'surfacecontainerhigh,0.0')
            self.assertEqual(control.opacity, 1.0)
        self.assertEqual(field.value, '原文')
        self.assertEqual(field.border, border)
        self.assertEqual(selector.value, 'a')
        self.assertEqual(selector.menu_style.bgcolor, 'surfacecontainerhigh,0.0')
        self.assertEqual(selector.menu_style.elevation, 0)

    def test_settings_save_one_category_and_restore_defaults(self):
        view = SettingsView.__new__(SettingsView)
        view.config_service = self.config
        view._saved_page = self.page
        view._build_component_opacity_section()
        view._on_component_opacity_change('card', SimpleNamespace(control=SimpleNamespace(value=0.35)))
        self.assertEqual(self.config.get_config_value('card_background_opacity'), 0.35)
        self.assertEqual(ConfigService().get_config_value('card_background_opacity'), 0.45)
        view._save_appearance_changes()
        self.assertEqual(ConfigService().get_config_value('card_background_opacity'), 0.35)
        self.assertEqual(view._component_opacity_labels['card'].value, '35%')
        self.assertEqual(self.config.get_config_value('panel_background_opacity'), 0.65)
        view._reset_component_opacity()
        reloaded = ConfigService()
        for role, (key, _) in COMPONENT_SURFACES.items():
            self.assertEqual(reloaded.get_config_value(key), DEFAULT_COMPONENT_OPACITIES[key])
            self.assertEqual(view._component_opacity_sliders[role].value, DEFAULT_COMPONENT_OPACITIES[key])
            self.assertEqual(view._component_opacity_labels[role].value, f'{DEFAULT_COMPONENT_OPACITIES[key]:.0%}')
        self.assertEqual(self.page.update.call_count, 3)

    def test_imported_invalid_opacity_is_sanitized(self):
        keys = [key for key, _ in COMPONENT_SURFACES.values()]
        cases = [('bad', None), (None, None), (float('nan'), None),
                 (float('inf'), None), (-0.3, 0.0), (5, 1.0), ('0.4', 0.4)]
        for value, expected in cases:
            with self.subTest(value=value):
                config = self.config._sanitize_config(dict.fromkeys(keys, value), {})
                self.assertEqual([config[key] for key in keys],
                                 [DEFAULT_COMPONENT_OPACITIES[key] if expected is None else expected for key in keys])

    def test_input_previews_are_not_masked_by_a_panel_background(self):
        view = SettingsView.__new__(SettingsView)
        view.config_service = self.config
        view._saved_page = self.page
        section = view._build_component_opacity_section()
        fields = []

        def visit(control, inside_panel=False):
            if isinstance(control, (ft.TextField, ft.Dropdown)):
                self.assertFalse(inside_panel, 'A panel must not mask independent field previews')
                fields.append(control)
            inside_panel |= isinstance(control, SurfaceContainer)
            children = list(getattr(control, 'controls', []))
            content = getattr(control, 'content', None)
            if isinstance(content, ft.Control):
                children.append(content)
            for child in children:
                visit(child, inside_panel)

        visit(section)
        self.assertEqual(len(fields), 2)


if __name__ == '__main__':
    unittest.main()
