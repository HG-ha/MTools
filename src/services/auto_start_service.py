"""Current-user login startup for packaged Windows and macOS applications."""

import os
from pathlib import Path
import plistlib
import re
import sys
import tempfile
from xml.parsers.expat import ExpatError

from utils.file_utils import is_packaged_app
from utils.platform_utils import get_real_executable_path


class AutoStartService:
    KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    NAME = "MTools"
    MAC_LABEL = "com.hgha.mtools.autostart"

    @staticmethod
    def supported():
        return sys.platform in ("win32", "darwin")

    def _mac_agent_path(self):
        return Path.home() / "Library" / "LaunchAgents" / f"{self.MAC_LABEL}.plist"

    @staticmethod
    def _mac_app_bundle():
        # NSBundle.mainBundle().executablePath() is used by this helper on macOS.
        # Python's executable/argv may instead point inside the embedded runtime.
        executable = Path(get_real_executable_path()).resolve()
        for bundle in executable.parents:
            if bundle.suffix.lower() != ".app":
                continue
            try:
                info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
                binary = bundle / "Contents" / "MacOS" / info["CFBundleExecutable"]
                if (info.get("CFBundlePackageType") == "APPL" and binary.is_file()
                        and binary.resolve() == executable):
                    if "AppTranslocation" in bundle.parts:
                        raise RuntimeError("请先将软件移到应用程序目录，再开启开机自启动")
                    return bundle
            except (OSError, ValueError, KeyError, TypeError, ExpatError):
                continue
        raise RuntimeError("无法定位应用 .app，请使用正式打包版")

    def command(self):
        if not self.supported() or not is_packaged_app():
            raise RuntimeError("开机自启动仅支持 Windows / macOS 正式打包版")
        if sys.platform == "darwin":
            # LaunchServices opens the bundle and reuses an existing instance.
            # Never launch its embedded Python or a hard-coded MTools binary.
            return ["/usr/bin/open", "-a", str(self._mac_app_bundle())]
        executable = Path(get_real_executable_path()).resolve()
        # get_real_executable_path uses GetModuleFileNameW(NULL) on Windows,
        # not sys.executable / sys.argv[0] (which can point inside serious_python).
        # Keep the actual launcher name, including renamed/generated binaries.
        # Flet embeds Python: never register its interpreter or development host.
        if (not executable.is_file() or executable.suffix.lower() != ".exe"
                or re.fullmatch(r"(?:pythonw?[\d.]*|fletd?)", executable.stem, re.I)):
            raise RuntimeError("无法定位 MTools 主程序，请使用正式打包版")
        command = f'"{executable}"'
        if len(command) > 260:
            raise RuntimeError("程序路径过长，请将软件移到较短的路径后重试")
        return command

    def registered_command(self):
        """Return an exact registration snapshot (Windows command/macOS plist)."""
        if not self.supported():
            return None
        if sys.platform == "darwin":
            try:
                return self._mac_agent_path().read_bytes()
            except FileNotFoundError:
                return None
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.KEY, 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, self.NAME)
                return value
        except FileNotFoundError:
            return None

    def is_enabled(self):
        registration = self.registered_command()
        if sys.platform != "darwin":
            return bool(registration)
        if not registration:
            return False
        try:
            agent = plistlib.loads(registration)
            args = agent.get("ProgramArguments", [])
            return (agent.get("Label") == self.MAC_LABEL and agent.get("RunAtLoad") is True
                    and not agent.get("Disabled", False) and len(args) == 3
                    and args[:2] == ["/usr/bin/open", "-a"]
                    and isinstance(args[2], str) and Path(args[2]).is_absolute()
                    and Path(args[2]).suffix.lower() == ".app" and Path(args[2]).is_dir())
        except (ValueError, TypeError, AttributeError, ExpatError):
            return False

    def restore(self, command):
        """Restore the exact prior entry when saving the app setting fails."""
        if not self.supported():
            raise RuntimeError("此平台暂不支持开机自启动")
        if sys.platform == "darwin":
            path = self._mac_agent_path()
            if command is None:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
                    temporary = Path(file.name)
                    os.fchmod(file.fileno(), 0o600)
                    file.write(command)
                os.replace(temporary, path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            return
        import winreg
        if command is not None:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, self.NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.KEY, 0, winreg.KEY_SET_VALUE) as key:
                    try:
                        winreg.DeleteValue(key, self.NAME)
                    except FileNotFoundError:
                        pass
            except FileNotFoundError:
                pass

    def set_enabled(self, enabled):
        # Disabling must also work after an application move or in development.
        command = self.command() if enabled else None
        if enabled and sys.platform == "darwin":
            command = plistlib.dumps({
                "Label": self.MAC_LABEL,
                "ProgramArguments": command,
                "RunAtLoad": True,
                "KeepAlive": False,
                "LimitLoadToSessionType": "Aqua",
            })
        # launchd reads ~/Library/LaunchAgents at the next GUI login. Do not
        # bootstrap now: RunAtLoad would unnecessarily reopen the running app.
        self.restore(command)
