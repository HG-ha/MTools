"""Exercise Windows/macOS registration without modifying host login settings."""

from contextlib import nullcontext
import os
from pathlib import Path
import plistlib
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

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
        is_enabled=lambda:False,
        set_enabled=Mock(side_effect=PermissionError("access denied")))
    view.config_service = Mock()
    view._page = Mock()
    view._show_snackbar = Mock()
    control = SimpleNamespace(value=True)
    view._on_auto_start_switch_change(SimpleNamespace(control=control))
    assert control.value is False
    view.config_service.set_config_value.assert_not_called()


@pytest.fixture
def mac_startup(tmp_path):
    app = tmp_path / "重命名 with spaces.app"
    binary = app / "Contents/MacOS/renamed_launcher"
    binary.parent.mkdir(parents=True)
    binary.touch()
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleExecutable": binary.name, "CFBundlePackageType": "APPL"}))
    path = tmp_path / "LaunchAgents/com.hgha.mtools.autostart.plist"
    # Windows 没有 fchmod，模拟 macOS 注册时仍检查请求的权限位。
    permissions = patch.object(os, "fchmod", create=True) if os.name == "nt" else nullcontext()
    with permissions, patch("services.auto_start_service.sys.platform", "darwin"), \
         patch("services.auto_start_service.is_packaged_app", return_value=True), \
         patch("services.auto_start_service.get_real_executable_path", return_value=binary), \
         patch.object(AutoStartService, "_mac_agent_path", return_value=path):
        yield AutoStartService(), app, path


def test_mac_registers_actual_bundle_once_per_login_and_removes_own_file(mac_startup):
    service, app, path = mac_startup
    assert service.supported() and not service.is_enabled()
    service.set_enabled(True)
    agent = plistlib.loads(path.read_bytes())
    assert agent["ProgramArguments"] == ["/usr/bin/open", "-a", str(app)]
    assert agent["RunAtLoad"] is True
    assert agent["KeepAlive"] is False  # Closing MTools must not reopen it.
    assert agent["LimitLoadToSessionType"] == "Aqua"
    if os.name == "nt":
        os.fchmod.assert_called_once_with(ANY, 0o600)
    else:
        assert path.stat().st_mode & 0o777 == 0o600
    assert service.is_enabled()
    other = path.parent / "other.plist"
    other.write_bytes(b"untouched")
    # Disable remains available if the installed bundle has since moved.
    with patch("services.auto_start_service.is_packaged_app", return_value=False):
        service.set_enabled(False)
        service.set_enabled(False)
    assert not path.exists() and not service.is_enabled()
    assert other.read_bytes() == b"untouched"


def test_mac_resolves_ns_bundle_instead_of_python_paths(mac_startup):
    service, app, path = mac_startup
    bundle = SimpleNamespace(executablePath=lambda:str(app / "Contents/MacOS/renamed_launcher"))
    with patch.dict("sys.modules", Foundation=SimpleNamespace(NSBundle=SimpleNamespace(mainBundle=lambda:bundle))), \
         patch("sys.executable", "/embedded/runtime/python3.12"), \
         patch("sys.argv", ["/internal/app/src/main.py"]), \
         patch("services.auto_start_service.get_real_executable_path", side_effect=get_real_executable_path):
        assert service.command() == ["/usr/bin/open", "-a", str(app)]


def test_mac_failed_atomic_write_preserves_prior_agent(mac_startup):
    service, app, path = mac_startup
    service.set_enabled(True)
    previous = path.read_bytes()
    with patch("services.auto_start_service.os.replace", side_effect=PermissionError("denied")):
        with pytest.raises(PermissionError):
            service.set_enabled(True)
    assert path.read_bytes() == previous
    assert list(path.parent.iterdir()) == [path]


def test_mac_can_restore_exact_registration_after_config_failure(mac_startup):
    service, app, path = mac_startup
    service.set_enabled(True)
    previous = service.registered_command()
    service.set_enabled(False)
    service.restore(previous)
    assert path.read_bytes() == previous and service.is_enabled()


@pytest.mark.parametrize("contents", [b"garbage", b"<?xml version='1.0'?><plist>", plistlib.dumps([])])
def test_mac_invalid_agent_is_not_shown_as_enabled_and_can_be_disabled(mac_startup, contents):
    service, app, path = mac_startup
    path.parent.mkdir(parents=True)
    path.write_bytes(contents)
    assert not service.is_enabled()
    service.set_enabled(False)
    assert not path.exists()


def test_mac_development_or_non_bundle_launcher_cannot_be_registered(mac_startup):
    service, app, path = mac_startup
    with patch("services.auto_start_service.is_packaged_app", return_value=False):
        with pytest.raises(RuntimeError, match="打包版"):
            service.set_enabled(True)
    with patch("services.auto_start_service.get_real_executable_path", return_value=Path("/usr/bin/python3")):
        with pytest.raises(RuntimeError, match=".app"):
            service.set_enabled(True)
    assert not path.exists()
