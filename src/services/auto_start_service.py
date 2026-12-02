"""Current-user Windows login startup for the packaged MTools executable."""

from pathlib import Path
import re
import sys

from utils.file_utils import is_packaged_app
from utils.platform_utils import get_real_executable_path


class AutoStartService:
    KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    NAME = "MTools"

    @staticmethod
    def supported():
        return sys.platform == "win32"

    def command(self):
        if not self.supported() or not is_packaged_app():
            raise RuntimeError("开机自启动仅支持 Windows 正式打包版")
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
        if not self.supported():
            return None
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.KEY, 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, self.NAME)
                return value
        except FileNotFoundError:
            return None

    def restore(self, command):
        """Restore the exact prior entry when saving the app setting fails."""
        if not self.supported():
            raise RuntimeError("此平台暂不支持开机自启动")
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
        self.restore(self.command() if enabled else None)
