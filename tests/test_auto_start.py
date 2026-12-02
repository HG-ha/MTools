"""Exercise Windows registration without modifying the host login configuration."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from services.auto_start_service import AutoStartService
from utils.platform_utils import get_real_executable_path
from views.settings_view import SettingsView


@pytest.fixture
def registry():
    values = {"OtherApp": '"C:\\Other.exe"'}

    def query(key, name):
        if name not in values:
            raise FileNotFoundError(name)
        return values[name], 1

    def delete(key, name):
        if name not in values:
            raise FileNotFoundError(name)
        del values[name]

    reg = SimpleNamespace(HKEY_CURRENT_USER=1, KEY_READ=2, KEY_SET_VALUE=4, REG_SZ=1,
        OpenKey=Mock(side_effect=lambda *args:nullcontext("key")),
        CreateKeyEx=Mock(side_effect=lambda *args:nullcontext("key")), QueryValueEx=query,
        SetValueEx=lambda key,name,reserved,kind,value:values.__setitem__(name,value), DeleteValue=delete)
    with patch.dict("sys.modules", winreg=reg), patch("services.auto_start_service.sys.platform", "win32"):
        yield reg, values


def test_register_real_packaged_executable_quote_spaces_and_disable_idempotently(tmp_path, registry):
    reg, values = registry
    executable = tmp_path / "软件 with spaces" / "MTools.exe"
    executable.parent.mkdir()
    executable.touch()
    service = AutoStartService()
    with patch("services.auto_start_service.is_packaged_app", return_value=True), \
         patch("services.auto_start_service.get_real_executable_path", return_value=executable):
        service.set_enabled(True)
    assert service.registered_command() == f'"{executable}"'
    assert "--minimized" not in values["MTools"]  # No startup argument that the app cannot handle.
    reg.CreateKeyEx.assert_called_with(reg.HKEY_CURRENT_USER, service.KEY, 0, reg.KEY_SET_VALUE)
    service.set_enabled(False)
    service.set_enabled(False)
    assert service.registered_command() is None
    assert values == {"OtherApp": '"C:\\Other.exe"'}


@pytest.mark.parametrize("name", ["python.exe", "python312.exe", "pythonw.exe", "flet.exe", "fletd.exe", "main.py"])
def test_never_register_embedded_interpreter_or_dev_host(tmp_path, registry, name):
    _, values = registry
    executable = tmp_path / name
    executable.touch()
    with patch("services.auto_start_service.is_packaged_app", return_value=True), \
         patch("services.auto_start_service.get_real_executable_path", return_value=executable):
        with pytest.raises(RuntimeError, match="主程序"):
            AutoStartService().set_enabled(True)
    assert "MTools" not in values


def test_development_build_cannot_enable_but_can_remove_old_registration(registry):
    _, values = registry
    values["MTools"] = '"C:\\Old MTools.exe" --minimized'
    with patch("services.auto_start_service.is_packaged_app", return_value=False):
        with pytest.raises(RuntimeError, match="打包版"):
            AutoStartService().set_enabled(True)
        AutoStartService().set_enabled(False)
    assert "MTools" not in values


def test_settings_rolls_back_exact_registration_when_config_cannot_save(registry):
    _, values = registry
    previous = '"C:\\Old MTools.exe" --minimized'
    values["MTools"] = previous
    view = SettingsView.__new__(SettingsView)
    view.auto_start_service = AutoStartService()
    view.config_service = SimpleNamespace(set_config_value=Mock(return_value=False),
                                         get_config_value=lambda *args:True)
    view._page = Mock()
    view._show_snackbar = Mock()
    control = SimpleNamespace(value=False)
    view._on_auto_start_switch_change(SimpleNamespace(control=control))
    assert values["MTools"] == previous
    assert control.value is True
    assert "失败" in view._show_snackbar.call_args.args[0]


def test_flet_uses_os_launcher_even_with_embedded_python_and_internal_argv(tmp_path, registry):
    # serious_python sets Python's interpreter/program paths independently of
    # the Flutter process executable. The launcher can have any file name.
    launcher = tmp_path / "My renamed 工具箱.exe"
    launcher.touch()

    def module_filename(module, buffer, size):
        buffer.value = str(launcher)
        return len(str(launcher))

    kernel = SimpleNamespace(GetModuleFileNameW=Mock(side_effect=module_filename))
    with patch("ctypes.windll", SimpleNamespace(kernel32=kernel), create=True), \
         patch("sys.executable", str(tmp_path / "python312.exe")), \
         patch("sys.argv", [str(tmp_path / "data/flutter_assets/app/src/main.py")]), \
         patch("services.auto_start_service.is_packaged_app", return_value=True):
        assert get_real_executable_path() == launcher
        AutoStartService().set_enabled(True)
    assert registry[1]["MTools"] == f'"{launcher}"'
    assert kernel.GetModuleFileNameW.call_args.args[0] is None
    assert kernel.GetModuleFileNameW.call_args.args[2] == 32768


def test_settings_returns_to_actual_state_on_permission_error():
    view = SettingsView.__new__(SettingsView)
    view.auto_start_service = SimpleNamespace(registered_command=lambda:None,
        set_enabled=Mock(side_effect=PermissionError("access denied")))
    view.config_service = Mock()
    view._page = Mock()
    view._show_snackbar = Mock()
    control = SimpleNamespace(value=True)
    view._on_auto_start_switch_change(SimpleNamespace(control=control))
    assert control.value is False
    view.config_service.set_config_value.assert_not_called()
