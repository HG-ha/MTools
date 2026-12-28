# -*- coding: utf-8 -*-
"""自动更新与自动重启唤醒回归测试。"""

import ast
import json
import re
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services.auto_updater import AutoUpdater
from utils.platform_utils import build_clean_relaunch_env, request_admin_restart


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_build_clean_relaunch_env_strips_flet_and_embedded_python_vars():
    """确保 Flet 1.0.5 putIfAbsent 敏感端口及嵌入式 Python 变量被彻底剥离。"""
    polluted = {
        "PATH": r"C:\Windows\system32;C:\Windows",
        "SYSTEMROOT": r"C:\Windows",
        "USERPROFILE": r"C:\Users\Tester",
        "TEMP": r"C:\Users\Tester\AppData\Local\Temp",
        "HOME": "/Users/tester",
        "FLET_DART_BRIDGE_PORT": "59123",
        "FLET_DART_BRIDGE_EXIT_PORT": "59124",
        "FLET_ASSETS_DIR": r"F:\MTools\app\assets",
        "FLET_APP_CONSOLE": r"C:\Users\Tester\AppData\Local\MTools\console.log",
        "FLET_APP_STORAGE_DATA": r"C:\Users\Tester\AppData\Roaming\MTools\data",
        "FLET_APP_STORAGE_CACHE": r"C:\Users\Tester\AppData\Local\MTools\cache",
        "FLET_APP_STORAGE_TEMP": r"C:\Users\Tester\AppData\Local\Temp",
        "FLET_PLATFORM": "windows",
        "SERIOUS_PYTHON_SITE_PACKAGES": r"F:\MTools\site-packages",
        "PYTHONHOME": r"F:\MTools",
        "PYTHONPATH": r"F:\MTools\app;F:\MTools\site-packages",
        "PYTHONEXECUTABLE": r"F:\MTools\MTools.exe",
        "PYTHONINSPECT": "1",
        "VIRTUAL_ENV": "/tmp/venv",
        "REQUESTS_CA_BUNDLE": r"F:\MTools\site-packages\certifi\cacert.pem",
        "SSL_CERT_FILE": r"F:\MTools\site-packages\certifi\cacert.pem",
        "__PYVENV_LAUNCHER__": "/usr/bin/python3",
        "_MEIPASS": r"C:\Temp\_MEI1234",
    }

    cleaned = build_clean_relaunch_env(polluted)

    assert cleaned["PATH"] == polluted["PATH"]
    assert cleaned["SYSTEMROOT"] == polluted["SYSTEMROOT"]
    assert cleaned["USERPROFILE"] == polluted["USERPROFILE"]
    assert cleaned["HOME"] == polluted["HOME"]

    for forbidden in (
        "FLET_DART_BRIDGE_PORT",
        "FLET_DART_BRIDGE_EXIT_PORT",
        "FLET_ASSETS_DIR",
        "FLET_APP_CONSOLE",
        "FLET_APP_STORAGE_DATA",
        "FLET_PLATFORM",
        "SERIOUS_PYTHON_SITE_PACKAGES",
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONEXECUTABLE",
        "PYTHONINSPECT",
        "VIRTUAL_ENV",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_FILE",
        "__PYVENV_LAUNCHER__",
        "_MEIPASS",
    ):
        assert forbidden not in cleaned


def test_windows_ps1_and_bat_scripts_avoid_self_delete_and_console_traps(tmp_path: Path, monkeypatch):
    """验证 Windows 更新脚本位于解压目录外、含 UTF-8 BOM、无 timeout/pause 陷阱且带三级唤醒。"""
    extract_root = tmp_path / "mtools_update_abc123"
    extracted = extract_root / "extracted"
    extracted.mkdir(parents=True)
    (extracted / "MTools.exe").write_bytes(b"MZ-new")
    (extracted / "app").mkdir()
    (extracted / "app" / "main.pyc").write_bytes(b"pyc")

    target_dir = tmp_path / "软件工具 (MTools) & O'Reilly"
    target_dir.mkdir(parents=True)

    monkeypatch.setenv("FLET_DART_BRIDGE_PORT", "61111")
    monkeypatch.setenv("SERIOUS_PYTHON_SITE_PACKAGES", str(target_dir / "site-packages"))

    updater = AutoUpdater()
    popen_calls = []

    def fake_popen(cmd, **kwargs):
        popen_calls.append((cmd, kwargs))
        return SimpleNamespace(pid=4242)

    # 1) 测试主路径：PowerShell (update.ps1)
    with (
        patch.object(updater, "_find_powershell_executable", return_value=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"),
        patch.object(updater, "_shutdown_for_update") as mock_shutdown,
        patch("services.auto_updater.subprocess.Popen", side_effect=fake_popen),
        patch("services.auto_updater.tempfile.gettempdir", return_value=str(tmp_path)),
    ):
        updater._create_windows_update_script(extracted, target_dir, exit_callback=lambda: None)

    assert len(popen_calls) == 1
    mock_shutdown.assert_called_once()
    ps_cmd, ps_kwargs = popen_calls[0]
    assert "-ExecutionPolicy" in ps_cmd and "Bypass" in ps_cmd
    ps_script_path = Path(ps_cmd[-1])
    assert ps_script_path.exists()
    assert ps_script_path.suffix == ".ps1"
    # 脚本绝对不能位于 extract_root 内（否则清理 extract_root 时会自删导致无法执行启动新版本）
    assert not ps_script_path.is_relative_to(extract_root)
    assert Path(ps_kwargs["cwd"]) == tmp_path
    assert "FLET_DART_BRIDGE_PORT" not in ps_kwargs["env"]
    assert "SERIOUS_PYTHON_SITE_PACKAGES" not in ps_kwargs["env"]

    raw_bytes = ps_script_path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf"), "PowerShell 5.1 需要 UTF-8 BOM 才能可靠解析中文路径"
    ps_text = raw_bytes.decode("utf-8-sig")
    assert "O''Reilly" in ps_text
    assert "软件工具 (MTools)" in ps_text
    assert "timeout /t" not in ps_text.lower()
    assert "robocopy.exe" in ps_text
    assert "FLET_" in ps_text and "SERIOUS_PYTHON_" in ps_text
    assert "Start-Process -FilePath $TargetExe -WorkingDirectory $TargetDir -WindowStyle Normal" in ps_text
    assert "WScript.Shell" in ps_text
    assert "explorer.exe" in ps_text

    # 2) 测试极端环境回退路径：Batch (.bat)
    popen_calls.clear()
    with (
        patch.object(updater, "_find_powershell_executable", return_value=None),
        patch.object(updater, "_shutdown_for_update"),
        patch("services.auto_updater.subprocess.Popen", side_effect=fake_popen),
        patch("services.auto_updater.tempfile.gettempdir", return_value=str(tmp_path)),
    ):
        updater._create_windows_update_script(extracted, target_dir, exit_callback=None)

    assert len(popen_calls) == 1
    bat_cmd, bat_kwargs = popen_calls[0]
    bat_script_path = Path(bat_cmd[-1])
    assert bat_script_path.exists()
    assert bat_script_path.suffix == ".bat"
    assert not bat_script_path.is_relative_to(extract_root)
    bat_text = bat_script_path.read_text(encoding="utf-8")
    assert "timeout " not in bat_text.lower()
    assert "\npause" not in bat_text.lower()
    assert 'set "FLET_DART_BRIDGE_PORT="' in bat_text
    # 确保先启动新程序、再清理 extract_root 与自身
    assert bat_text.index("start \"\" /D") < bat_text.index("rmdir /s /q")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell 端到端测试仅在 macOS/Linux 执行")
def test_unix_update_script_end_to_end_replaces_bundle_preserves_user_data_and_wakes_clean_env(tmp_path: Path):
    """真实执行生成的 bash 更新脚本：验证等待旧进程、清理废弃 pyc、保留便携 tools/、清洗环境变量并成功唤醒新版。"""
    target_dir = tmp_path / "MToolsApp"
    (target_dir / "app" / "utils").mkdir(parents=True)
    (target_dir / "app" / "obsolete_old.pyc").write_bytes(b"stale-v1")
    (target_dir / "app" / "main.pyc").write_bytes(b"main-v1")
    # 模拟用户在应用目录下放置了便携扩展与模型目录（如 tools/llama_cpp、models/）
    (target_dir / "tools" / "llama_cpp").mkdir(parents=True)
    (target_dir / "tools" / "llama_cpp" / "llama-server").write_text("keep-me", encoding="utf-8")
    (target_dir / "models").mkdir(parents=True)
    (target_dir / "models" / "qwen.gguf").write_bytes(b"gguf-weights")
    (target_dir / "MTools").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    os.chmod(target_dir / "MTools", 0o755)

    extract_root = tmp_path / "mtools_update_e2e"
    actual_source = extract_root / "extracted"
    (actual_source / "app" / "utils").mkdir(parents=True)
    (actual_source / "app" / "main.pyc").write_bytes(b"main-v2")
    (actual_source / "app" / "utils" / "window_geometry.pyc").write_bytes(b"win-geom-v2")

    report_file = tmp_path / "woken_v2_report.json"
    v2_exe = actual_source / "MTools"
    v2_exe.write_text(
        f"""#!/usr/bin/env python3
import json, os
data = {{
    "version": "v2",
    "cwd": os.getcwd(),
    "flet_vars": {{k: v for k, v in os.environ.items() if k.startswith("FLET_") or k.startswith("SERIOUS_PYTHON_")}},
    "pythonhome": os.environ.get("PYTHONHOME"),
    "pythonpath": os.environ.get("PYTHONPATH"),
    "requests_ca": os.environ.get("REQUESTS_CA_BUNDLE"),
}}
with open({str(report_file)!r}, "w", encoding="utf-8") as f:
    json.dump(data, f)
""",
        encoding="utf-8",
    )
    os.chmod(v2_exe, 0o755)

    # 启动一个真实的模拟旧版主进程，0.35 秒后自行退出
    old_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.35)"])

    script_path = tmp_path / f"mtools_updater_{old_proc.pid}.sh"
    script_content = AutoUpdater._build_unix_update_script(
        old_pid=old_proc.pid,
        actual_source=actual_source,
        extract_root=extract_root,
        target_dir=target_dir,
        target_exe=target_dir / "MTools",
    )
    script_path.write_text(script_content, encoding="utf-8")
    os.chmod(script_path, 0o755)

    # 故意注入污染的 FLET / SERIOUS_PYTHON / PYTHONHOME 环境变量，检验脚本自身也有防御清洗能力
    polluted_env = os.environ.copy()
    polluted_env.update({
        "TMPDIR": str(tmp_path),
        "FLET_DART_BRIDGE_PORT": "51111",
        "FLET_DART_BRIDGE_EXIT_PORT": "51112",
        "SERIOUS_PYTHON_SITE_PACKAGES": "/old/dead/site-packages",
        "PYTHONHOME": "/old/dead/pythonhome",
        "PYTHONPATH": "/old/dead/pythonpath",
        "REQUESTS_CA_BUNDLE": "/old/dead/cacert.pem",
    })

    proc = subprocess.run(
        ["/bin/bash", str(script_path)],
        cwd=str(tmp_path),
        env=polluted_env,
        timeout=15,
        check=True,
    )
    assert proc.returncode == 0
    old_proc.wait(timeout=2)

    # 等待后台唤醒的新版可执行文件写出报告
    deadline = time.time() + 5.0
    while time.time() < deadline and not report_file.exists():
        time.sleep(0.05)

    assert report_file.exists(), "更新脚本未能成功唤醒新版主程序"
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["version"] == "v2"
    assert Path(report["cwd"]).resolve() == target_dir.resolve()
    assert report["flet_vars"] == {}
    assert report["pythonhome"] is None
    assert report["pythonpath"] is None
    assert report["requests_ca"] is None

    # 验证新文件就位、废弃 pyc 被清除、用户便携目录完好无损
    assert (target_dir / "app" / "main.pyc").read_bytes() == b"main-v2"
    assert (target_dir / "app" / "utils" / "window_geometry.pyc").read_bytes() == b"win-geom-v2"
    assert not (target_dir / "app" / "obsolete_old.pyc").exists()
    assert (target_dir / "tools" / "llama_cpp" / "llama-server").read_text(encoding="utf-8") == "keep-me"
    assert (target_dir / "models" / "qwen.gguf").read_bytes() == b"gguf-weights"
    assert not extract_root.exists()
    assert not script_path.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="macOS shell 替换脚本测试仅在 POSIX 环境执行")
def test_macos_update_script_end_to_end_atomic_swap_and_open_shim(tmp_path: Path):
    """验证 macOS 更新脚本原子替换 .app bundle、剥离环境变量并以 open -n 唤醒。"""
    install_dir = tmp_path / "Apps"
    target_app = install_dir / "MTools.app"
    (target_app / "Contents" / "MacOS").mkdir(parents=True)
    (target_app / "Contents" / "MacOS" / "MTools").write_text("old-v1", encoding="utf-8")

    extract_root = tmp_path / "mtools_update_mac"
    new_app = extract_root / "extracted" / "MTools.app"
    (new_app / "Contents" / "MacOS").mkdir(parents=True)
    (new_app / "Contents" / "MacOS" / "MTools").write_text("new-v2", encoding="utf-8")

    open_marker = tmp_path / "mac_open_called.json"
    fake_open = tmp_path / "fake_open"
    fake_open.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys
with open({str(open_marker)!r}, "w", encoding="utf-8") as f:
    json.dump({{
        "argv": sys.argv[1:],
        "flet_port": os.environ.get("FLET_DART_BRIDGE_PORT"),
        "sp_site": os.environ.get("SERIOUS_PYTHON_SITE_PACKAGES"),
    }}, f)
""",
        encoding="utf-8",
    )
    os.chmod(fake_open, 0o755)

    old_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"])
    script_content = AutoUpdater._build_macos_update_script(
        old_pid=old_proc.pid,
        original_uid=os.getuid(),
        new_app=new_app,
        extract_root=extract_root,
        target_app=target_app,
    ).replace("/usr/bin/open", str(fake_open))

    script_path = tmp_path / "mtools_updater_mac.sh"
    script_path.write_text(script_content, encoding="utf-8")
    os.chmod(script_path, 0o755)

    polluted_env = os.environ.copy()
    polluted_env.update({
        "TMPDIR": str(tmp_path),
        "FLET_DART_BRIDGE_PORT": "60001",
        "SERIOUS_PYTHON_SITE_PACKAGES": "/old/sp",
    })

    subprocess.run(["/bin/bash", str(script_path)], cwd=str(tmp_path), env=polluted_env, timeout=15, check=True)
    old_proc.wait(timeout=2)

    assert (target_app / "Contents" / "MacOS" / "MTools").read_text(encoding="utf-8") == "new-v2"
    assert open_marker.exists()
    open_info = json.loads(open_marker.read_text(encoding="utf-8"))
    assert open_info["argv"] == ["-n", str(target_app)]
    assert open_info["flet_port"] is None
    assert open_info["sp_site"] is None
    assert not extract_root.exists()
    assert not script_path.exists()


def test_request_admin_restart_windows_scrubs_env_during_shellexecute_and_restores_on_cancel(monkeypatch, tmp_path: Path):
    """验证 Windows UAC 提权重启在调用 ShellExecuteW 时已剥离 FLET_DART_BRIDGE_PORT，且用户取消 UAC 时无损恢复。"""
    fake_exe = tmp_path / "MTools.exe"
    fake_exe.write_bytes(b"MZ")

    monkeypatch.setattr("utils.platform_utils.sys.platform", "win32")
    monkeypatch.setattr("utils.platform_utils.get_real_executable_path", lambda: fake_exe)
    monkeypatch.setenv("FLET_DART_BRIDGE_PORT", "57777")
    monkeypatch.setenv("SERIOUS_PYTHON_SITE_PACKAGES", str(tmp_path / "site-packages"))

    captured_env_during_call = {}

    def fake_shell_execute(hwnd, op, file, params, directory, show):
        captured_env_during_call["FLET_DART_BRIDGE_PORT"] = os.environ.get("FLET_DART_BRIDGE_PORT")
        captured_env_during_call["SERIOUS_PYTHON_SITE_PACKAGES"] = os.environ.get("SERIOUS_PYTHON_SITE_PACKAGES")
        captured_env_during_call["op"] = op
        captured_env_during_call["file"] = file
        captured_env_during_call["directory"] = directory
        return 5  # <= 32 表示用户取消或拒绝 UAC

    fake_ctypes = SimpleNamespace(
        windll=SimpleNamespace(
            shell32=SimpleNamespace(ShellExecuteW=fake_shell_execute)
        )
    )
    with patch.dict(sys.modules, {"ctypes": fake_ctypes}):
        ok = request_admin_restart()

    assert ok is False
    assert captured_env_during_call["op"] == "runas"
    assert captured_env_during_call["file"] == str(fake_exe)
    assert captured_env_during_call["directory"] == str(tmp_path)
    # 调用 ShellExecuteW 的瞬间必须已经剥离旧端口变量
    assert captured_env_during_call["FLET_DART_BRIDGE_PORT"] is None
    assert captured_env_during_call["SERIOUS_PYTHON_SITE_PACKAGES"] is None
    # 用户取消 UAC 后，当前存活进程的环境变量必须恢复原状
    assert os.environ.get("FLET_DART_BRIDGE_PORT") == "57777"
    assert os.environ.get("SERIOUS_PYTHON_SITE_PACKAGES") == str(tmp_path / "site-packages")


def test_update_ui_entrypoints_never_call_unawaited_window_close():
    """静态 AST 校验：所有自动更新 UI 入口均不得同步裸调 Flet 1.0.5 协程 window.close()，且统一出口识别 _main_view_instance。"""
    targets = [
        PROJECT_ROOT / "src" / "main.py",
        PROJECT_ROOT / "src" / "views" / "main_view.py",
        PROJECT_ROOT / "src" / "views" / "_settings" / "font_update_about_mixin.py",
        PROJECT_ROOT / "src" / "components" / "update_dialog.py",
    ]
    for path in targets:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "close" and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "window":
                    pytest.fail(f"{path} 中存在未 await 的 window.close() 调用（Flet 1.0.5 中为协程，同步调用不会退出应用）")

    dialog_src = (PROJECT_ROOT / "src" / "components" / "update_dialog.py").read_text(encoding="utf-8")
    assert "_main_view_instance" in dialog_src


def test_update_dialog_adaptive_sizing_metadata_pills_and_settings_about_card():
    """验证更新弹窗在 600px 小窗口/大窗口下的自适应紧凑尺寸、包体积胶囊以及设置页「关于与更新」卡片对齐与状态。"""
    from unittest.mock import MagicMock
    import flet as ft
    from components.update_dialog import (
        compute_adaptive_update_dialog_dims,
        format_eta_seconds,
        format_transfer_speed,
        show_update_dialog,
    )
    from services.update_service import (
        UpdateInfo,
        UpdateService,
        UpdateStatus,
        format_package_size,
        format_release_date,
    )
    from views.settings_view import SettingsView

    assert format_package_size(195454566) == "186.4 MB"
    assert format_package_size(1481763717) == "1.38 GB"
    assert format_release_date("2026-12-12T13:05:00Z") == "2026-12-12"
    assert format_transfer_speed(12.5 * 1024 * 1024) == "12.5 MB/s"
    assert "秒" in format_eta_seconds(18)
    assert "分" in format_eta_seconds(125)
    assert "CUDA Full" in UpdateService.get_friendly_platform_label("Windows_amd64_CUDA_FULL")

    # 800x600 最小窗口下，日志区高度必须收缩以避免遮挡底部按钮；短日志进一步自适应紧凑高度
    small_page = SimpleNamespace(window=SimpleNamespace(width=800, height=600), width=800, height=600)
    long_notes = "\n".join(f"- 新增特性与优化项 {i}" for i in range(25))
    dw_small, nh_small = compute_adaptive_update_dialog_dims(small_page, long_notes)
    assert 420 <= dw_small <= 530
    assert 125 <= nh_small <= 245

    _, nh_short = compute_adaptive_update_dialog_dims(small_page, "- 小幅修复")
    assert nh_short < nh_small

    # 验证统一弹窗完整渲染版本对比、包大小、平台变体与发布日期
    mock_page = MagicMock()
    mock_page.window.width = 1070
    mock_page.window.height = 700
    info = UpdateInfo(
        status=UpdateStatus.UPDATE_AVAILABLE,
        current_version="0.2.20",
        latest_version="0.2.21",
        release_notes=long_notes,
        download_url="https://gh-proxy.org/https://github.com/HG-ha/MTools/releases/download/v0.2.21/MTools_Windows_amd64.zip",
        raw_download_url="https://github.com/HG-ha/MTools/releases/download/v0.2.21/MTools_Windows_amd64.zip",
        asset_name="MTools_Windows_amd64.zip",
        asset_size=195454566,
        published_at="2026-12-12",
        platform_label="Windows x64 · CUDA Full",
    )
    cfg = SimpleNamespace(get_config_value=lambda k, d=None: d, set_config_value=lambda k, v: True)
    dlg = show_update_dialog(mock_page, info, cfg, allow_skip=True)
    assert dlg is not None

    collected_texts: list[str] = []

    def _walk(ctrl):
        if ctrl is None or isinstance(ctrl, (str, int, float, bool)):
            return
        if isinstance(ctrl, ft.Row) and getattr(ctrl, "wrap", False):
            for child in ctrl.controls or []:
                assert not getattr(child, "expand", False), "Row(wrap=True) 内严禁直接放置 expand=True 子控件"
        if isinstance(ctrl, ft.Text) and ctrl.value:
            collected_texts.append(str(ctrl.value))
        for attr in ("title", "content", "controls", "actions"):
            val = getattr(ctrl, attr, None)
            if isinstance(val, list):
                for c in val:
                    _walk(c)
            elif val is not None:
                _walk(val)

    _walk(dlg)
    joined = " | ".join(collected_texts)
    assert "v0.2.20 → v0.2.21" in joined
    assert "186.4 MB" in joined
    assert "Windows x64 · CUDA Full" in joined
    assert "2026-12-12" in joined

    # 验证设置页「关于与更新」区域：空闲时状态条隐藏无空白跳动，检测到新版后展示包大小与立即更新按钮
    sv = SettingsView.__new__(SettingsView)
    sv._page = MagicMock()
    sv._saved_page = sv._page
    sv.config_service = cfg
    about_box = sv._build_about_section()
    _walk(about_box)
    assert sv.update_status_row.visible is False

    sv._update_check_result(info)
    assert sv.update_status_row.visible is True
    assert sv.update_download_button.visible is True
    assert sv.update_size_pill_holder.visible is True
    about_texts: list[str] = []

    def _collect_about(c):
        if isinstance(c, ft.Text) and c.value:
            about_texts.append(str(c.value))
        for attr in ("content", "controls"):
            val = getattr(c, attr, None)
            if isinstance(val, list):
                for item in val:
                    _collect_about(item)
            elif val is not None and not isinstance(val, (str, int, float, bool)):
                _collect_about(val)

    _collect_about(about_box)
    assert any("186.4 MB" in t for t in about_texts)


@pytest.mark.asyncio
async def test_download_update_cancellation_and_fallback_url_switch(tmp_path: Path):
    """验证下载中途点击「取消下载」立即清理临时目录，且主源失败时自动平滑切换备用直链。"""
    import threading
    import httpx
    from services.auto_updater import AutoUpdater, UpdateCancelledError

    updater = AutoUpdater()
    cancel_ev = threading.Event()
    payload = b"PK\x03\x04" + b"x" * (200 * 1024)

    class FakeStreamResponse:
        def __init__(self, should_fail: bool = False):
            self.status_code = 200
            self.headers = {"content-length": str(len(payload))}
            self._should_fail = should_fail

        async def __aenter__(self):
            if self._should_fail:
                raise httpx.ConnectError("primary proxy unreachable")
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def raise_for_status(self):
            return None

        async def aiter_bytes(self, chunk_size: int = 65536):
            for offset in range(0, len(payload), 32768):
                yield payload[offset : offset + 32768]

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def stream(self, method: str, url: str, headers=None):
            return FakeStreamResponse(should_fail=("bad-proxy" in url))

    # 1) 测试主代理源失败后自动切换到 raw fallback URL 成功下载
    with (
        patch("services.auto_updater.httpx.AsyncClient", FakeClient),
        patch("services.auto_updater.tempfile.mkdtemp", side_effect=lambda prefix="": str(tmp_path / "dl_fallback")),
    ):
        (tmp_path / "dl_fallback").mkdir(parents=True, exist_ok=True)
        dl_path = await updater.download_update(
            "https://bad-proxy.example/MTools_Windows_amd64.zip",
            expected_size=len(payload),
            fallback_urls=["https://github.com/HG-ha/MTools/releases/download/v0.2.21/MTools_Windows_amd64.zip"],
        )
        assert dl_path.exists()
        assert dl_path.read_bytes() == payload

    # 2) 测试下载中途触发 cancel_event 时抛 UpdateCancelledError 并清理临时目录
    cancel_dir = tmp_path / "dl_cancel"
    cancel_dir.mkdir(parents=True, exist_ok=True)

    def _cancel_on_first_chunk(downloaded: int, total: int) -> None:
        if downloaded > 0:
            cancel_ev.set()

    with (
        patch("services.auto_updater.httpx.AsyncClient", FakeClient),
        patch("services.auto_updater.tempfile.mkdtemp", side_effect=lambda prefix="": str(cancel_dir)),
    ):
        with pytest.raises(UpdateCancelledError):
            await updater.download_update(
                "https://github.com/HG-ha/MTools/releases/download/v0.2.21/MTools_Windows_amd64.zip",
                _cancel_on_first_chunk,
                cancel_event=cancel_ev,
                expected_size=len(payload),
            )
    assert not cancel_dir.exists(), "取消下载后必须自动清理临时下载目录"


def _make_mini_project(root: Path, *, version: str = "0.2.21", extra_dep: str = "", flet_cli_ver: str = "1.0.5") -> Path:
    """构建最小真实项目结构供指纹与补丁打包测试使用。"""
    proj = root / "proj"
    (proj / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (proj / "src" / "assets").mkdir(parents=True, exist_ok=True)
    (proj / "extensions" / "flet-gpt-markdown").mkdir(parents=True, exist_ok=True)

    deps = ['"flet==1.0.5"', '"numpy==1.26.4"', '"flet-gpt-markdown"']
    if extra_dep:
        deps.append(f'"{extra_dep}"')
    deps_str = ",\n  ".join(deps)
    (proj / "pyproject.toml").write_text(
        f'[project]\nname = "MTools"\nversion = "{version}"\nrequires-python = ">=3.12,<3.13"\n'
        f"dependencies = [\n  {deps_str}\n]\n\n"
        '[tool.flet]\norg = "com.hgha"\nproduct = "MTools"\n',
        encoding="utf-8",
    )
    (proj / ".github" / "workflows" / "build.yml").write_text(
        f"steps:\n  - run: pip install flet-cli=={flet_cli_ver}\n",
        encoding="utf-8", newline="\n",
    )
    (proj / "flet_build.py").write_text("# flet build wrapper v1\n", encoding="utf-8")
    (proj / "src" / "assets" / "icon.png").write_bytes(b"\x89PNG-icon-v1")
    (proj / "extensions" / "flet-gpt-markdown" / "pubspec.yaml").write_text("name: flet_gpt_markdown\n", encoding="utf-8")
    (proj / "src" / "main.py").write_text("print('v1')\n", encoding="utf-8")
    return proj


def test_runtime_fingerprint_stability_and_invalidation_boundaries(tmp_path: Path):
    """验证基座指纹在日常改 src/ 与升版本号时保持恒定，而在改依赖/插件/图标/变体时必定变更。"""
    from utils.patch_builder import compute_runtime_fingerprint

    proj = _make_mini_project(tmp_path, version="0.2.21")
    fp_base = compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12")

    # 1) 升级版本号 + 新增/修改 src 业务代码 -> 指纹必须 100% 不变
    _make_mini_project(tmp_path, version="0.2.29")
    (proj / "src" / "new_feature.py").write_text("def hello(): return 42\n", encoding="utf-8")
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12") == fp_base

    # 2) flet_build.py 临时把本地扩展展开成 file:/// 绝对路径 -> 归一化后指纹仍不变
    raw = (proj / "pyproject.toml").read_text(encoding="utf-8").replace(
        '"flet-gpt-markdown"',
        '"flet-gpt-markdown @ file:///D:/a/MTools/MTools/extensions/flet-gpt-markdown"',
    )
    (proj / "pyproject.toml").write_text(raw, encoding="utf-8")
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12") == fp_base

    # 3) 不同 CUDA 变体 / Python 次版本 / 新增 pip 依赖 / 改原生扩展 / 改图标 / 升 flet-cli -> 指纹必须变化
    assert compute_runtime_fingerprint(proj, "Windows_amd64_CUDA_FULL", python_mm="3.12") != fp_base
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.13") != fp_base

    _make_mini_project(tmp_path, version="0.2.29", extra_dep="faster-whisper==1.1.0")
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12") != fp_base

    _make_mini_project(tmp_path, version="0.2.29", flet_cli_ver="1.0.6")
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12") != fp_base

    _make_mini_project(tmp_path, version="0.2.29")
    (proj / "extensions" / "flet-gpt-markdown" / "pubspec.yaml").write_text("name: changed\n", encoding="utf-8")
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12") != fp_base


def test_mpatch_generation_legacy_non_collision_and_manifest_selection(tmp_path: Path, monkeypatch):
    """验证 .mpatch 构建、旧客户端零误匹配，以及客户端指纹一致走增量 / 指纹变更自动回退完整包。"""
    import zipfile
    from services.update_service import UpdateService, UpdateStatus, _is_release_archive
    from utils.patch_builder import (
        RUNTIME_BASE_FILENAME,
        UPDATE_MANIFEST_FILENAME,
        aggregate_release_manifest,
        stamp_and_build_patch,
    )

    proj = _make_mini_project(tmp_path, version="0.2.22")
    build_win = tmp_path / "build" / "windows"
    (build_win / "app" / "utils").mkdir(parents=True)
    (build_win / "site-packages" / "onnxruntime").mkdir(parents=True)
    (build_win / "MTools.exe").write_bytes(b"MZ-host")
    (build_win / "app" / "main.pyc").write_bytes(b"main-v0222")
    (build_win / "app" / "utils" / "helper.pyc").write_bytes(b"helper-v0222")
    (build_win / "site-packages" / "onnxruntime" / "heavy.dll").write_bytes(b"H" * 65536)

    artifacts_dir = tmp_path / "artifacts" / "MTools_Windows_amd64"
    entry = stamp_and_build_patch(
        project_root=proj,
        build_dir=build_win,
        platform_name="Windows_amd64",
        version="0.2.22",
        out_dir=artifacts_dir,
    )

    # runtime_base.json 必须写于 app/ 外部（与 site-packages 同级），且不打入 .mpatch 内
    base_json_path = build_win / RUNTIME_BASE_FILENAME
    assert base_json_path.is_file()
    patch_file = artifacts_dir / entry["patch_asset"]
    assert patch_file.is_file()
    assert patch_file.suffix == ".mpatch"
    # 关键向后兼容保证：<= v0.2.20 老版本客户端绝不能把 .mpatch 或 manifest.json 当成完整包匹配！
    assert _is_release_archive(patch_file.name) is False
    assert _is_release_archive(UPDATE_MANIFEST_FILENAME) is False

    with zipfile.ZipFile(patch_file, "r") as zf:
        names = set(zf.namelist())
        assert "patch_meta.json" in names
        assert "app/main.pyc" in names
        assert RUNTIME_BASE_FILENAME not in names

    # 模拟完整包并汇总 manifest
    full_zip = artifacts_dir / "MTools_Windows_amd64.zip"
    full_zip.write_bytes(b"PK-full-" + b"F" * 200000)
    manifest_path = tmp_path / "artifacts" / UPDATE_MANIFEST_FILENAME
    manifest = aggregate_release_manifest(tmp_path / "artifacts", "0.2.22", manifest_path)

    release_json = {
        "tag_name": "v0.2.22",
        "body": "### 新增增量热更新",
        "html_url": "https://github.com/HG-ha/MTools/releases/tag/v0.2.22",
        "published_at": "2026-12-12T14:00:00Z",
        "assets": [
            # 故意把 .mpatch 放在列表最前面，检验完整包匹配不会被干扰
            {
                "name": patch_file.name,
                "size": patch_file.stat().st_size,
                "browser_download_url": f"https://github.com/HG-ha/MTools/releases/download/v0.2.22/{patch_file.name}",
            },
            {
                "name": UPDATE_MANIFEST_FILENAME,
                "size": manifest_path.stat().st_size,
                "browser_download_url": f"https://github.com/HG-ha/MTools/releases/download/v0.2.22/{UPDATE_MANIFEST_FILENAME}",
            },
            {
                "name": full_zip.name,
                "size": full_zip.stat().st_size,
                "browser_download_url": f"https://github.com/HG-ha/MTools/releases/download/v0.2.22/{full_zip.name}",
            },
        ],
    }

    svc = UpdateService()
    svc.current_version = "0.2.21"
    svc._is_china_network = False
    monkeypatch.setattr(svc, "get_platform_name", lambda: "Windows_amd64")

    # 情况 A：本地无 runtime_base.json（如 v0.2.20 升级）-> 必须走完整包
    monkeypatch.setattr("services.update_service.get_local_runtime_base", lambda: None)
    info_legacy = svc._finalize_release_info(release_json, lambda _u: manifest)
    assert info_legacy.status == UpdateStatus.UPDATE_AVAILABLE
    assert info_legacy.is_incremental is False
    assert info_legacy.asset_name == "MTools_Windows_amd64.zip"

    # 情况 B：本地基座指纹完全一致 -> 自动命中轻量 .mpatch 增量包，同时保留完整包回退地址
    local_base_match = json.loads(base_json_path.read_text(encoding="utf-8"))
    monkeypatch.setattr("services.update_service.get_local_runtime_base", lambda: local_base_match)
    info_inc = svc._finalize_release_info(release_json, lambda _u: manifest)
    assert info_inc.is_incremental is True
    assert info_inc.asset_name == patch_file.name
    assert info_inc.asset_size == patch_file.stat().st_size
    assert info_inc.patch_sha256 == entry["patch_sha256"]
    assert info_inc.full_asset_name == "MTools_Windows_amd64.zip"
    assert info_inc.full_asset_size == full_zip.stat().st_size

    # 情况 C：远端升级了第三方依赖导致指纹变化 -> 自动无缝回退完整包
    local_base_old = dict(local_base_match, runtime_fingerprint="0" * 64)
    monkeypatch.setattr("services.update_service.get_local_runtime_base", lambda: local_base_old)
    info_dep_changed = svc._finalize_release_info(release_json, lambda _u: manifest)
    assert info_dep_changed.is_incremental is False
    assert info_dep_changed.asset_name == "MTools_Windows_amd64.zip"


@pytest.mark.skipif(sys.platform != "darwin", reason="使用 macOS 原生 codesign 验证嵌套 Framework + TCC Entitlements 增量重签")
def test_macos_incremental_mpatch_preserves_tcc_entitlements_and_passes_strict_codesign(tmp_path: Path):
    """端到端真实签名验证：macOS .app 应用 .mpatch 仅替换内部 app/ 后，嵌套 Framework 与 TCC 权限完整保留且通过 codesign --verify --deep --strict。"""
    import plistlib
    import shutil
    from utils.patch_builder import stamp_and_build_patch

    proj = _make_mini_project(tmp_path, version="0.2.21")

    # 构造带真实嵌套 serious_python_darwin.framework/Resources/python.bundle 与 TCC Entitlements 的 MTools.app
    install_dir = tmp_path / "Applications"
    target_app = install_dir / "MTools.app"
    macos_bin = target_app / "Contents" / "MacOS" / "MTools"
    macos_bin.parent.mkdir(parents=True)
    shutil.copyfile("/usr/bin/true", macos_bin)
    macos_bin.chmod(0o755)
    (target_app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({
            "CFBundleExecutable": "MTools",
            "CFBundleIdentifier": "com.hgha.mtools.patchqa",
            "CFBundleName": "MTools",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "0.2.21",
        })
    )

    fw_dir = target_app / "Contents" / "Frameworks" / "serious_python_darwin.framework"
    fw_bin = fw_dir / "serious_python_darwin"
    fw_dir.mkdir(parents=True)
    shutil.copyfile("/usr/bin/true", fw_bin)
    fw_bin.chmod(0o755)
    (fw_dir / "Info.plist").write_bytes(
        plistlib.dumps({
            "CFBundleExecutable": "serious_python_darwin",
            "CFBundleIdentifier": "com.flet.serious-python-darwin",
            "CFBundlePackageType": "FMWK",
        })
    )

    py_res = fw_dir / "Resources" / "python.bundle" / "Contents" / "Resources"
    (py_res / "app").mkdir(parents=True)
    (py_res / "site-packages").mkdir(parents=True)
    (py_res / "app" / "main.pyc").write_bytes(b"v1-old-main")
    (py_res / "app" / "obsolete_v1.pyc").write_bytes(b"remove-me")
    (py_res / "site-packages" / "ort_core.so").write_bytes(b"keep-ort-binary")

    entitlements_plist = tmp_path / "entitlements.plist"
    entitlements_plist.write_bytes(
        plistlib.dumps({
            "com.apple.security.device.audio-input": True,
            "com.apple.security.automation.apple-events": True,
        })
    )

    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(fw_dir)], check=True, capture_output=True)
    subprocess.run(
        ["/usr/bin/codesign", "--force", "--sign", "-", "--entitlements", str(entitlements_plist), str(target_app)],
        check=True,
        capture_output=True,
    )

    # 先模拟 v0.2.21 打包标记 runtime_base.json（内部会保留权限重签并校验）
    stamp_and_build_patch(
        project_root=proj,
        build_dir=install_dir,
        platform_name="Darwin_arm64",
        version="0.2.21",
        out_dir=tmp_path / "out_v1",
    )

    # 再模拟 v0.2.22 构建产出 .mpatch
    build_v2 = tmp_path / "build_v2" / "MTools.app"
    shutil.copytree(target_app, build_v2)
    v2_app_dir = build_v2 / "Contents" / "Frameworks" / "serious_python_darwin.framework" / "Resources" / "python.bundle" / "Contents" / "Resources" / "app"
    (v2_app_dir / "main.pyc").write_bytes(b"v2-new-hotpatched-main")
    (v2_app_dir / "new_tool_v2.pyc").write_bytes(b"brand-new-tool")
    (v2_app_dir / "obsolete_v1.pyc").unlink()

    entry_v2 = stamp_and_build_patch(
        project_root=proj,
        build_dir=tmp_path / "build_v2",
        platform_name="Darwin_arm64",
        version="0.2.22",
        out_dir=tmp_path / "out_v2",
    )
    mpatch_v2 = tmp_path / "out_v2" / entry_v2["patch_asset"]

    # 用 AutoUpdater 解压 .mpatch 并执行真实 macOS 增量脚本
    updater = AutoUpdater()
    work_patch = tmp_path / "dl_work" / mpatch_v2.name
    work_patch.parent.mkdir(parents=True)
    shutil.copy2(mpatch_v2, work_patch)
    extracted_dir = updater.extract_update(work_patch)

    open_marker = tmp_path / "mac_patch_open.json"
    fake_open = tmp_path / "fake_open_patch"
    fake_open.write_text(
        f'#!/usr/bin/env python3\nimport json, sys\nopen({str(open_marker)!r}, "w").write(json.dumps(sys.argv[1:]))\n',
        encoding="utf-8",
    )
    fake_open.chmod(0o755)

    rel_app = updater._resolve_macos_rel_app_path(target_app, extracted_dir.parent)
    old_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.15)"])
    script_text = updater._build_macos_patch_script(
        old_pid=old_proc.pid,
        original_uid=os.getuid(),
        patch_app_dir=extracted_dir / "app",
        rel_app_path=rel_app,
        extract_root=extracted_dir.parent,
        target_app=target_app,
    ).replace("/usr/bin/open", str(fake_open))

    script_file = tmp_path / "run_mac_patch.sh"
    script_file.write_text(script_text, encoding="utf-8")
    script_file.chmod(0o755)

    env = os.environ.copy()
    env["TMPDIR"] = str(tmp_path)
    subprocess.run(["/bin/bash", str(script_file)], cwd=str(tmp_path), env=env, timeout=20, check=True)
    old_proc.wait(timeout=2)

    # 1) 验证内部 app/ 已精准热更、废弃 .pyc 已清理、site-packages 与 runtime_base.json 完好无损
    assert (py_res / "app" / "main.pyc").read_bytes() == b"v2-new-hotpatched-main"
    assert (py_res / "app" / "new_tool_v2.pyc").read_bytes() == b"brand-new-tool"
    assert not (py_res / "app" / "obsolete_v1.pyc").exists()
    assert (py_res / "site-packages" / "ort_core.so").read_bytes() == b"keep-ort-binary"
    assert json.loads((py_res / "runtime_base.json").read_text(encoding="utf-8"))["base_version"] == "0.2.21"

    # 2) 验证通过 macOS 最严格的 --verify --deep --strict 完整性校验
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(target_app)],
        check=True,
        capture_output=True,
    )

    # 3) 验证原有的 TCC Entitlements（麦克风、AppleEvents）未被重签抹除
    ent_dump = subprocess.run(
        ["/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", str(target_app)],
        check=True,
        capture_output=True,
    ).stdout
    parsed_ent = plistlib.loads(ent_dump)
    assert parsed_ent.get("com.apple.security.device.audio-input") is True
    assert parsed_ent.get("com.apple.security.automation.apple-events") is True
    assert json.loads(open_marker.read_text(encoding="utf-8")) == ["-n", str(target_app)]


@pytest.mark.asyncio
async def test_corrupt_incremental_sha256_automatically_falls_back_to_full_package(tmp_path: Path):
    """验证当增量包 SHA-256 校验失败时，AutoUpdater 自动无感回退下载完整编译包。"""
    from services.update_service import UpdateInfo, UpdateStatus

    updater = AutoUpdater()
    bad_patch_bytes = b"corrupted-mpatch-stream"
    good_full_bytes = b"PK\x03\x04-valid-full-package"

    info = UpdateInfo(
        status=UpdateStatus.UPDATE_AVAILABLE,
        current_version="0.2.21",
        latest_version="0.2.22",
        download_url="https://mirror.example/MTools_Patch_Windows_amd64.mpatch",
        raw_download_url="https://github.com/example/MTools_Patch_Windows_amd64.mpatch",
        asset_name="MTools_Patch_Windows_amd64.mpatch",
        asset_size=len(bad_patch_bytes),
        is_incremental=True,
        patch_sha256="f" * 64,  # 故意与 bad_patch_bytes 不匹配
        full_download_url="https://mirror.example/MTools_Windows_amd64.zip",
        raw_full_download_url="https://github.com/example/MTools_Windows_amd64.zip",
        full_asset_name="MTools_Windows_amd64.zip",
        full_asset_size=len(good_full_bytes),
    )

    class FakeResp:
        def __init__(self, body: bytes):
            self.status_code = 200
            self.headers = {"content-length": str(len(body))}
            self._body = body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        async def aiter_bytes(self, chunk_size: int = 65536):
            yield self._body

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method: str, url: str, headers=None):
            if url.endswith(".mpatch"):
                return FakeResp(bad_patch_bytes)
            return FakeResp(good_full_bytes)

    async def fake_check_async():
        return info

    with (
        patch.object(updater.update_service, "check_update_async", side_effect=fake_check_async),
        patch("services.auto_updater.httpx.AsyncClient", FakeClient),
    ):
        res_info, dl_path = await updater.check_and_download_update()

    assert dl_path is not None and dl_path.exists()
    try:
        assert res_info.status == UpdateStatus.UPDATE_AVAILABLE
        assert res_info.is_incremental is False
        assert dl_path.name == "MTools_Windows_amd64.zip"
        assert dl_path.read_bytes() == good_full_bytes
    finally:
        import shutil
        shutil.rmtree(dl_path.parent, ignore_errors=True)




def test_release_asset_matching_never_crosses_cuda_variant():
    """标准版用户绝不能因资产排列顺序被匹配到 _CUDA / _CUDA_FULL 完整包（Windows_amd64 是其子串）。"""
    from services.update_service import UpdateService

    assets = [
        {"name": "MTools_Windows_amd64_CUDA_FULL.zip", "size": 1600, "browser_download_url": "u-full"},
        {"name": "MTools_Windows_amd64_CUDA.zip", "size": 900, "browser_download_url": "u-cuda"},
        {"name": "MTools_Patch_Windows_amd64.mpatch", "size": 5, "browser_download_url": "u-patch"},
        {"name": "MTools_Windows_amd64.zip", "size": 210, "browser_download_url": "u-std"},
        {"name": "MTools_Linux_amd64_CUDA.tar.gz", "size": 700, "browser_download_url": "u-lcuda"},
        {"name": "MTools_Linux_amd64.tar.gz", "size": 200, "browser_download_url": "u-linux"},
    ]
    assert UpdateService._match_release_asset(assets, "Windows_amd64")[1] == "MTools_Windows_amd64.zip"
    assert UpdateService._match_release_asset(assets, "Windows_amd64_CUDA")[1] == "MTools_Windows_amd64_CUDA.zip"
    assert UpdateService._match_release_asset(assets, "Windows_amd64_CUDA_FULL")[1] == "MTools_Windows_amd64_CUDA_FULL.zip"
    assert UpdateService._match_release_asset(assets, "Linux_amd64")[1] == "MTools_Linux_amd64.tar.gz"
    # CUDA_FULL 缺失时按 CUDA -> 标准版顺序降级
    no_full = [a for a in assets if "CUDA_FULL" not in a["name"]]
    assert UpdateService._match_release_asset(no_full, "Windows_amd64_CUDA_FULL")[1] == "MTools_Windows_amd64_CUDA.zip"


def test_fingerprint_tracks_actual_installed_distributions_and_ci_scripts(tmp_path: Path):
    """依赖用 >= 范围约束时，pyproject 不变但实际解析版本变化 / CI 原生后处理脚本变化，都必须使指纹失效。"""
    from utils.patch_builder import compute_runtime_fingerprint

    proj = _make_mini_project(tmp_path)
    sp = tmp_path / "sp"
    (sp / "numpy-1.26.4.dist-info").mkdir(parents=True)
    (sp / "certifi-2026.1.1.dist-info").mkdir(parents=True)
    fp1 = compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12", site_packages_dir=sp)
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12", site_packages_dir=sp) == fp1

    # 传递依赖（certifi）升级不应让增量更新失效
    (sp / "certifi-2026.1.1.dist-info").rename(sp / "certifi-2026.2.9.dist-info")
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12", site_packages_dir=sp) == fp1

    # 直接依赖（numpy）实际解析版本变化必须失效
    (sp / "numpy-1.26.4.dist-info").rename(sp / "numpy-1.26.5.dist-info")
    fp2 = compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12", site_packages_dir=sp)
    assert fp2 != fp1

    # CRLF / LF 换行差异不应导致漂移，但内容变化必须失效
    wf = proj / ".github" / "workflows" / "build.yml"
    wf.write_bytes(wf.read_bytes().replace(b"\n", b"\r\n"))
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12", site_packages_dir=sp) == fp2
    (proj / "scripts").mkdir(exist_ok=True)
    (proj / "scripts" / "fetch_zlibwapi.py").write_text("# changed native step\n", encoding="utf-8")
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12", site_packages_dir=sp) != fp2


def test_ci_patch_script_runs_without_any_project_dependencies(tmp_path: Path):
    """CI 运行器只装了 flet-cli：打包脚本必须在零第三方依赖的纯净 Python 3.12 中可运行。"""
    import shutil as _sh

    uv = _sh.which("uv")
    if not uv:
        pytest.skip("需要 uv 创建隔离的纯净 Python 环境")
    build = tmp_path / "build" / "windows"
    (build / "app").mkdir(parents=True)
    (build / "site-packages" / "flet-1.0.5.dist-info").mkdir(parents=True)
    (build / "app" / "main.pyc").write_bytes(b"pyc")
    out = tmp_path / "out"
    script = PROJECT_ROOT / "scripts" / "build_incremental_patch.py"
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    res = subprocess.run(
        [uv, "run", "--no-project", "--isolated", "--python", "3.12", "python", "-I", str(script),
         "stamp", "--build-dir", str(build), "--artifact-name", "MTools_Windows_amd64",
         "--version", "0.2.21", "--out-dir", str(out)],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=180,
    )
    assert res.returncode == 0, res.stderr
    assert (out / "MTools_Patch_Windows_amd64.mpatch").is_file()
    assert (out / "MTools_Windows_amd64.manifest_entry.json").is_file()
    assert (build / "runtime_base.json").is_file()

    (tmp_path / "arts").mkdir()
    _sh.copy2(out / "MTools_Windows_amd64.manifest_entry.json", tmp_path / "arts")
    res2 = subprocess.run(
        [uv, "run", "--no-project", "--isolated", "--python", "3.12", "python", "-I", str(script),
         "aggregate", "--artifacts-dir", str(tmp_path / "arts"), "--version", "0.2.21",
         "--out", str(tmp_path / "arts" / "MTools_update_manifest.json")],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=180,
    )
    assert res2.returncode == 0, res2.stderr
    manifest = json.loads((tmp_path / "arts" / "MTools_update_manifest.json").read_text(encoding="utf-8"))
    assert "Windows_amd64" in manifest["platforms"]


@pytest.mark.asyncio
async def test_overseas_direct_github_url_stays_first_candidate(tmp_path: Path):
    """海外直连用户：首选的官方直链必须排第一，不能被强制绕到国内镜像。"""
    from services.auto_updater import AutoUpdater

    updater = AutoUpdater()
    tried: list[str] = []
    raw = "https://github.com/HG-ha/MTools/releases/download/v0.2.21/MTools_Windows_amd64.zip"

    class _Resp:
        status_code = 200
        headers = {"content-length": "8"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def raise_for_status(self):
            return None

        async def aiter_bytes(self, chunk_size=65536):
            yield b"PK\x03\x04data"

    class _Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url, headers=None):
            tried.append(url)
            return _Resp()

    from services.github_accel_service import LocalGithubAccelProxy
    with (
        patch.object(LocalGithubAccelProxy, "instance", return_value=SimpleNamespace(proxy_url="")),
        patch("services.auto_updater.httpx.AsyncClient", _Client),
    ):
        p = await updater.download_update(raw)
    try:
        assert tried[0] == raw
    finally:
        import shutil as _sh
        _sh.rmtree(p.parent, ignore_errors=True)


def test_workflow_digest_only_tracks_build_job(tmp_path: Path):
    """改发版作业、触发条件或注释不应让增量失效；改构建作业步骤必须失效。"""
    from utils.patch_builder import _workflow_build_job_digest

    wf = tmp_path / "build.yml"
    base = (
        "name: Build\n"
        "on:\n  push:\n    tags: ['v*']\n"
        "jobs:\n"
        "  build:\n    runs-on: windows-latest\n    steps:\n      - run: python flet_build.py windows\n"
        "  release:\n    needs: build\n    steps:\n      - run: echo notes\n"
    )
    wf.write_text(base, encoding="utf-8")
    d0 = _workflow_build_job_digest(wf)

    wf.write_text(base.replace("echo notes", "echo better notes").replace("tags: ['v*']", "branches: [main]")
                  .replace("  build:\n", "  build:\n    # just a comment\n"), encoding="utf-8")
    assert _workflow_build_job_digest(wf) == d0

    wf.write_text(base.replace("python flet_build.py windows", "python flet_build.py windows --strip-dlls"),
                  encoding="utf-8")
    assert _workflow_build_job_digest(wf) != d0

    # 真实工作流必须能识别到 build 作业（否则会退化为整文件哈希）
    real = PROJECT_ROOT / ".github" / "workflows" / "build.yml"
    from utils.patch_builder import _sha256_text_normalized
    assert _workflow_build_job_digest(real) != _sha256_text_normalized(real)


def test_runtime_dependencies_are_pinned_for_reproducible_builds():
    """运行时依赖必须精确固定（== ），否则每次 CI 构建解析版本不同，增量热更新会频繁失效。"""
    import tomllib

    deps = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    loose = [
        d for d in deps
        if re.search(r"(>=|<|~=|>)", d.split(";")[0])
        and "platform_machine == 'x86_64'" not in d  # Intel Mac 构建已停用
    ]
    assert loose == [], f"存在未固定版本的运行时依赖: {loose}"


def test_stale_flet_dart_bridge_port_self_healing_relaunch(tmp_path: Path, monkeypatch):
    """验证 <= v0.2.20 旧更新器泄漏失效 FLET_DART_BRIDGE_PORT 时的跨平台单次自愈重拉起与防循环熔断。"""
    from utils import platform_utils

    fake_mac_app = tmp_path / "MTools.app"
    (fake_mac_app / "Contents").mkdir(parents=True)
    (fake_mac_app / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")

    fake_win_exe = tmp_path / "win" / "MTools.exe"
    fake_win_exe.parent.mkdir(parents=True)
    fake_win_exe.write_bytes(b"MZ")

    # 1) 未打包开发态或无 FLET_DART_BRIDGE_PORT 时严禁触发
    monkeypatch.delenv("MTOOLS_BRIDGE_RECOVERED", raising=False)
    monkeypatch.delenv("FLET_DART_BRIDGE_PORT", raising=False)
    monkeypatch.delenv("FLET_ASSETS_DIR", raising=False)
    monkeypatch.delenv("FLET_PLATFORM", raising=False)
    assert platform_utils.relaunch_clean_app_once(exit_current=False) is False

    monkeypatch.setenv("FLET_DART_BRIDGE_PORT", "3248109371937691")
    assert platform_utils.relaunch_clean_app_once(exit_current=False) is False

    # 2) 模拟旧版 v0.2.20 污染环境（含 FLET_*、LD_LIBRARY_PATH、__AUTHORIZATION 等）
    monkeypatch.setenv("FLET_ASSETS_DIR", str(fake_mac_app / "Contents" / "Resources" / "app" / "assets"))
    monkeypatch.setenv("FLET_DART_BRIDGE_EXIT_PORT", "4647815038361919")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/old/cv2/lib")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/old/dyld")
    monkeypatch.setenv("__AUTHORIZATION", "auth 5")
    monkeypatch.setenv("_BASH_IMPLICIT_DASH_PEE", "-p")
    monkeypatch.setenv("ORT_DISABLE_LOGGING", "1")
    monkeypatch.setenv("USER", "yiming")

    captured = []

    def _fake_popen(cmd, **kwargs):
        captured.append((cmd, kwargs))
        return SimpleNamespace(pid=4242)

    monkeypatch.setattr(platform_utils.subprocess, "Popen", _fake_popen)

    # macOS 分支
    monkeypatch.setattr(platform_utils.sys, "platform", "darwin")
    monkeypatch.setattr(platform_utils, "resolve_macos_app_bundle_path", lambda: fake_mac_app)
    assert platform_utils.relaunch_clean_app_once(exit_current=False) is True
    assert captured[-1][0] == ["/usr/bin/open", "-n", str(fake_mac_app)]
    spawned_env = captured[-1][1]["env"]
    assert spawned_env.get("MTOOLS_BRIDGE_RECOVERED") == "1"
    assert spawned_env.get("USER") == "yiming"
    for forbidden in (
        "FLET_DART_BRIDGE_PORT",
        "FLET_DART_BRIDGE_EXIT_PORT",
        "FLET_ASSETS_DIR",
        "LD_LIBRARY_PATH",
        "DYLD_LIBRARY_PATH",
        "__AUTHORIZATION",
        "_BASH_IMPLICIT_DASH_PEE",
        "ORT_DISABLE_LOGGING",
    ):
        assert forbidden not in spawned_env, f"{forbidden} 未被剥离"

    # Windows 分支
    monkeypatch.setattr(platform_utils.sys, "platform", "win32")
    monkeypatch.setattr(platform_utils, "get_real_executable_path", lambda: fake_win_exe)
    assert platform_utils.relaunch_clean_app_once(exit_current=False) is True
    assert captured[-1][0] == [str(fake_win_exe)]
    assert captured[-1][1]["env"].get("MTOOLS_BRIDGE_RECOVERED") == "1"

    # 3) MTOOLS_BRIDGE_RECOVERED=1 熔断标记已存在时严禁二次触发，杜绝死循环
    monkeypatch.setenv("MTOOLS_BRIDGE_RECOVERED", "1")
    prev_count = len(captured)
    assert platform_utils.relaunch_clean_app_once(exit_current=False) is False
    assert len(captured) == prev_count


def test_macos_icon_inputs_only_affect_darwin_fingerprint(tmp_path: Path):
    """验证修改 macOS AppIcon.icon 仅更新 Darwin 基座指纹，不误伤 Windows/Linux 增量包命中。"""
    from utils.patch_builder import compute_runtime_fingerprint

    proj = _make_mini_project(tmp_path, version="0.2.22")
    icon_dir = proj / "scripts" / "macos_icon" / "AppIcon.icon" / "Assets"
    icon_dir.mkdir(parents=True, exist_ok=True)
    (proj / "scripts" / "compile_macos_icon.py").write_text("# v1\n", encoding="utf-8")
    (icon_dir.parent / "icon.json").write_text('{"fill": "v1"}\n', encoding="utf-8")
    (icon_dir / "glyph.svg").write_text("<svg/>\n", encoding="utf-8")

    fp_mac_1 = compute_runtime_fingerprint(proj, "Darwin_arm64", python_mm="3.12")
    fp_win_1 = compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12")
    fp_lin_1 = compute_runtime_fingerprint(proj, "Linux_amd64", python_mm="3.12")

    (icon_dir.parent / "icon.json").write_text('{"fill": "v2-dark"}\n', encoding="utf-8")
    assert compute_runtime_fingerprint(proj, "Darwin_arm64", python_mm="3.12") != fp_mac_1
    assert compute_runtime_fingerprint(proj, "Windows_amd64", python_mm="3.12") == fp_win_1
    assert compute_runtime_fingerprint(proj, "Linux_amd64", python_mm="3.12") == fp_lin_1


def test_compile_macos_liquid_icon_generates_dark_aqua_appearance(tmp_path: Path):
    """在具备 Xcode 26+ actool 的 macOS 主机上实测编译多外观 AppIcon.icon，校验 NSAppearanceNameDarkAqua。"""
    if sys.platform != "darwin":
        pytest.skip("macOS actool test only")

    import importlib.util
    import plistlib
    import subprocess

    spec = importlib.util.spec_from_file_location(
        "_compile_macos_icon", PROJECT_ROOT / "scripts" / "compile_macos_icon.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    app_dir = tmp_path / "MTools.app" / "Contents"
    (app_dir / "Resources").mkdir(parents=True)
    (app_dir / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.hgha.mtools.pytest", "CFBundleName": "MTools"})
    )

    ok = mod.compile_macos_liquid_icon(tmp_path / "MTools.app", strict=False)
    if not ok:
        pytest.skip("当前 macOS 主机 Xcode actool 版本低于 26")

    car = app_dir / "Resources" / "Assets.car"
    icns = app_dir / "Resources" / "AppIcon.icns"
    assert car.is_file() and car.stat().st_size > 1024
    assert icns.is_file() and icns.stat().st_size > 1024

    info = subprocess.check_output(
        ["xcrun", "--sdk", "macosx", "assetutil", "--info", str(car)], text=True
    )
    assert "NSAppearanceNameDarkAqua" in info
    assert "NSAppearanceNameAqua" in info

    merged_plist = plistlib.loads((app_dir / "Info.plist").read_bytes())
    assert merged_plist.get("CFBundleIconFile") == "AppIcon"
    assert merged_plist.get("CFBundleIconName") == "AppIcon"


def test_update_ui_never_exposes_incremental_jargon_to_user():
    """验证更新弹窗与设置页在命中增量更新时，仅对用户展示简洁的『包大小 X.X MB』，绝不露出『增量包/免下完整包』等技术术语。"""
    import flet as ft
    from components.update_dialog import show_update_dialog
    from services.update_service import UpdateInfo, UpdateStatus

    class DummyPage:
        width = 1070
        height = 700

        def show_dialog(self, dlg):
            self.last_dialog = dlg

        def pop_dialog(self):
            pass

        def update(self):
            pass

    page = DummyPage()
    inc_info = UpdateInfo(
        status=UpdateStatus.UPDATE_AVAILABLE,
        current_version="0.2.22",
        latest_version="0.2.23",
        release_notes="修复若干细节问题",
        download_url="https://example.com/MTools_Patch_Darwin_arm64.mpatch",
        asset_name="MTools_Patch_Darwin_arm64.mpatch",
        asset_size=5_615_085,
        is_incremental=True,
        full_download_url="https://example.com/MTools_Darwin_arm64.tar.gz",
        full_asset_name="MTools_Darwin_arm64.tar.gz",
        full_asset_size=206_781_517,
    )

    dlg = show_update_dialog(page, inc_info)
    assert dlg is not None

    texts: list[str] = []

    def _collect(ctrl):
        if ctrl is None:
            return
        if isinstance(ctrl, ft.Text) and ctrl.value:
            texts.append(str(ctrl.value))
        for attr in ("content", "title"):
            child = getattr(ctrl, attr, None)
            if child is not None:
                _collect(child)
        for seq_attr in ("controls", "actions"):
            seq = getattr(ctrl, seq_attr, None)
            if isinstance(seq, (list, tuple)):
                for item in seq:
                    _collect(item)

    _collect(dlg)
    joined = " | ".join(texts)
    assert "包大小 5.4 MB" in joined
    assert "增量" not in joined
    assert "免下完整包" not in joined


@pytest.mark.asyncio
async def test_auto_updater_survives_process_temp_dir_shutdown_wipe_and_replaces_app(tmp_path: Path, monkeypatch):
    """回归测试：复现 main.py 绑定 {data_dir}/temp + 注册退出清空钩子后，自动更新文件绝不能在退出时被自删。"""
    import tarfile
    import tempfile as std_tempfile
    from services.config_service import ConfigService
    from utils.lifecycle import AppLifecycleRegistry

    prev_tempdir = std_tempfile.tempdir
    prev_bound = ConfigService._PROCESS_TEMP_BOUND
    prev_bound_tmp = ConfigService._BOUND_TEMP_DIR
    prev_bound_data = ConfigService._BOUND_DATA_DIR
    saved_callbacks = dict(AppLifecycleRegistry._cleanup_callbacks)

    try:
        data_root = tmp_path / "mtools_data"
        data_root.mkdir(parents=True, exist_ok=True)
        cfg = ConfigService.__new__(ConfigService)
        cfg.config = {"data_dir": str(data_root), "use_default_data_dir": False}

        bound_temp = cfg.activate_process_temp_dir()
        assert bound_temp == (data_root / "temp").resolve()
        AppLifecycleRegistry.register(
            "process_temp_dir",
            lambda: cfg.cleanup_temp_dir(max_age_seconds=0.0),
        )

        # 在 {data_dir}/temp 中放入常规工具中间缓存与兜底保护前缀目录
        normal_cache = bound_temp / "ffmpeg_frame_001.tmp"
        normal_cache.write_bytes(b"transient-cache")
        legacy_in_temp = bound_temp / "mtools_update_legacy_guard"
        legacy_in_temp.mkdir(parents=True, exist_ok=True)
        (legacy_in_temp / "payload.bin").write_bytes(b"must-survive")

        # 构造真实 .tar.gz 更新包（内含新版 MTools.app）
        src_bundle_dir = tmp_path / "pkg_build"
        src_mac_bin = src_bundle_dir / "MTools.app" / "Contents" / "MacOS"
        src_mac_bin.mkdir(parents=True, exist_ok=True)
        (src_mac_bin / "MTools").write_text("new-v0.2.30-binary", encoding="utf-8")
        archive_file = tmp_path / "MTools_Darwin_arm64.tar.gz"
        with tarfile.open(archive_file, "w:gz") as tf:
            tf.add(src_bundle_dir / "MTools.app", arcname="MTools.app")
        archive_bytes = archive_file.read_bytes()

        class FakeStreamResp:
            status_code = 200
            headers = {"content-length": str(len(archive_bytes))}

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            def raise_for_status(self):
                return None

            async def aiter_bytes(self, chunk_size: int = 65536):
                yield archive_bytes

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            def stream(self, method: str, url: str, headers=None):
                return FakeStreamResp()

        updater = AutoUpdater()
        with patch("services.auto_updater.httpx.AsyncClient", FakeAsyncClient):
            dl_path = await updater.download_update(
                "https://github.com/HG-ha/MTools/releases/download/v0.2.30/MTools_Darwin_arm64.tar.gz",
                expected_size=len(archive_bytes),
            )

        # 1) 验证更新下载包自动落入独立的 {data_dir}/updater_cache，而非会被退出清空的 {data_dir}/temp
        expected_cache_root = (data_root / "updater_cache").resolve()
        assert dl_path.resolve().is_relative_to(expected_cache_root)
        assert not dl_path.resolve().is_relative_to(bound_temp)

        extract_dir = updater.extract_update(dl_path)
        assert (extract_dir / "MTools.app" / "Contents" / "MacOS" / "MTools").is_file()

        # 准备旧版安装目标
        install_dir = tmp_path / "Applications"
        target_app = install_dir / "MTools.app"
        (target_app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
        (target_app / "Contents" / "MacOS" / "MTools").write_text("old-v0.2.27-binary", encoding="utf-8")

        spawned: list[tuple[list[str], dict]] = []

        def intercept_popen(cmd, **kwargs):
            spawned.append((list(cmd), kwargs))
            return SimpleNamespace(pid=77777)

        # 模拟真实退出回调里像 title_bar._close_window 一样再次触发 AppLifecycleRegistry.shutdown_all()
        with (
            patch("services.auto_updater.subprocess.Popen", side_effect=intercept_popen),
            patch.object(updater, "_force_exit_application"),
        ):
            updater._create_macos_update_script(
                extract_dir,
                target_app,
                exit_callback=lambda: AppLifecycleRegistry.shutdown_all(),
            )

        assert len(spawned) == 1
        cmd, popen_kw = spawned[0]
        assert popen_kw.get("stdin") == subprocess.DEVNULL
        assert popen_kw.get("stdout") == subprocess.DEVNULL
        assert popen_kw.get("stderr") == subprocess.DEVNULL
        script_path = Path(cmd[-1])
        assert script_path.is_file()
        assert script_path.resolve().is_relative_to(expected_cache_root)

        # 2) 即使显式强制调用 cleanup_temp_dir(max_age_seconds=0.0)，常规缓存被清掉，
        #    但 updater_cache 中的待更新包与 temp 内的受保护更新目录均完好无损
        cfg.cleanup_temp_dir(max_age_seconds=0.0)
        assert not normal_cache.exists(), "普通工具临时文件应在退出时正常清理"
        assert legacy_in_temp.is_dir() and (legacy_in_temp / "payload.bin").is_file()
        assert (extract_dir / "MTools.app" / "Contents" / "MacOS" / "MTools").is_file()
        assert script_path.is_file()

        # 3) 在 macOS/Linux 上真实运行该脚本（替换旧 PID 与 /usr/bin/open），验证 ditto 替换与自动重启 100% 成功
        if sys.platform != "win32":
            open_marker = tmp_path / "relaunch_verified.json"
            fake_open = tmp_path / "fake_open_verify"
            fake_open.write_text(
                f'#!/usr/bin/env python3\nimport json, sys\n'
                f'open({str(open_marker)!r}, "w").write(json.dumps(sys.argv[1:]))\n',
                encoding="utf-8",
            )
            fake_open.chmod(0o755)

            dummy_old = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.1)"])
            patched_script = (
                script_path.read_text(encoding="utf-8")
                .replace(f"OLD_PID={os.getpid()}", f"OLD_PID={dummy_old.pid}")
                .replace("/usr/bin/open", str(fake_open))
            )
            script_path.write_text(patched_script, encoding="utf-8")

            env = os.environ.copy()
            env["TMPDIR"] = str(tmp_path)
            subprocess.run(["/bin/bash", str(script_path)], cwd=str(expected_cache_root), env=env, timeout=15, check=True)
            dummy_old.wait(timeout=2)

            assert (target_app / "Contents" / "MacOS" / "MTools").read_text(encoding="utf-8") == "new-v0.2.30-binary"
            assert json.loads(open_marker.read_text(encoding="utf-8")) == ["-n", str(target_app)]
            assert not extract_dir.parent.exists(), "更新完成后应自动清理 updater_cache 下的本次解压目录"
            assert not script_path.exists(), "更新脚本完成后应自删除"
    finally:
        std_tempfile.tempdir = prev_tempdir
        ConfigService._PROCESS_TEMP_BOUND = prev_bound
        ConfigService._BOUND_TEMP_DIR = prev_bound_tmp
        ConfigService._BOUND_DATA_DIR = prev_bound_data
        with AppLifecycleRegistry._lock:
            AppLifecycleRegistry._cleanup_callbacks.clear()
            AppLifecycleRegistry._cleanup_callbacks.update(saved_callbacks)


def test_force_exit_application_terminates_worker_children_without_killing_updater_script():
    """回归测试：_force_exit_application 清理子进程时必须豁免外部更新脚本进程树，防止自杀导致更新中断。"""
    updater = AutoUpdater()
    worker_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    updater_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)", "mtools_updater_guard_test.sh"],
        start_new_session=(sys.platform != "win32"),
    )
    updater._updater_pid = updater_proc.pid

    try:
        with patch("os._exit") as mock_os_exit:
            updater._force_exit_application()
            mock_os_exit.assert_called_once_with(0)

        worker_proc.wait(timeout=3)
        assert worker_proc.poll() is not None, "普通业务子进程应被正常终止"
        assert updater_proc.poll() is None, "外部更新器脚本进程绝不能被 _force_exit_application 误杀"
    finally:
        for p in (worker_proc, updater_proc):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=2)
