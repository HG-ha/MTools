# -*- coding: utf-8 -*-
"""随手记事本（多进程持久化、视图编辑预览、MCP 接口）、剪贴板后台常驻指示及 macOS 免权限 Carbon 系统级全局热键回归测试。"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import MagicMock

import flet as ft

from services.active_tools_service import ActiveToolsManager
from services.config_service import ConfigService
from services.global_hotkey_service import GlobalHotkeyService
from services.notepad_service import NotepadService
from services.platform_productivity_service import ClipboardHistoryService
from views.others.notepad_view import NotepadView
from views.others.others_view import OthersView


def _mock_page() -> MagicMock:
    p = MagicMock()
    p.overlay = []
    p.controls = []
    p.services = []
    p.theme_mode = ft.ThemeMode.DARK
    p.width = 1200.0
    p.height = 800.0
    p.window = MagicMock()
    p.window.width = 1200
    p.window.height = 800
    p._notepad_service = None
    p._pending_notepad_id = None
    return p


class _IsolatedConfig:
    """纯内存隔离配置桩，绝不写入用户真实 config.dat。"""

    def __init__(self, data_dir: Path, values: dict | None = None) -> None:
        self._dir = data_dir
        self._data = dict(values or {})

    def get_data_dir(self) -> Path:
        return self._dir

    def get_config_value(self, key: str, default=None):
        return self._data.get(key, default)

    def set_config_value(self, key: str, value) -> bool:
        self._data[key] = value
        return True

    def save_config(self) -> bool:
        return True

    def record_tool_usage(self, name: str) -> None:
        pass

    def is_tool_pinned(self, tool_id: str) -> bool:
        return False


def test_notepad_service_crud_cross_process_sync_and_import_export() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_notepad_svc_"))
    store = tmp_dir / "notepad_notes.json"

    svc1 = NotepadService(store_path=store)
    first = svc1.get_or_create_active_note()
    assert first["id"]

    n_a = svc1.create_note(title="接口联调记录", content="POST /v1/chat\nAuthorization: Bearer xxx", color_tag="blue")
    n_b = svc1.create_note(title="", content="# 今日待办\n1. 修复热键\n2. 增加记事本", color_tag="green", pinned=True)
    assert n_b["display_title"] == "今日待办"

    # 置顶笔记始终排在最前
    listed = svc1.list_notes()
    assert listed[0]["id"] == n_b["id"]
    assert len(svc1.list_notes(query="Bearer")) == 1
    assert len(svc1.list_notes(color_tag="blue")) == 1

    # 模拟独立系统级悬浮窗子进程修改同一份 JSON 文件，主进程自动通过 mtime_ns 感知同步
    time.sleep(0.01)
    svc_popup = NotepadService(store_path=store)
    svc_popup.update_note(n_a["id"], content="由系统级悬浮便签实时写入的新内容")

    reloaded = svc1.get_note(n_a["id"])
    assert reloaded is not None
    assert reloaded["content"] == "由系统级悬浮便签实时写入的新内容"

    # 导入与导出
    md_in = tmp_dir / "draft.md"
    md_in.write_text("Hello MTools Scratchpad\n第二行", encoding="utf-8")
    imported = svc1.import_files([md_in])
    assert len(imported) == 1 and imported[0]["title"] == "draft"

    md_out = tmp_dir / "exported.md"
    svc1.export_note(imported[0]["id"], md_out)
    assert "Hello MTools Scratchpad" in md_out.read_text(encoding="utf-8")

    st = NotepadService.compute_stats("Hello 世界\nLine2")
    assert st["lines"] == 2 and st["words"] == 4


def test_notepad_view_editing_preview_and_others_view_parity() -> None:
    ActiveToolsManager.reset_for_tests()
    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_notepad_view_"))
    cfg = _IsolatedConfig(tmp_dir)
    page = _mock_page()
    page._notepad_service = NotepadService(store_path=tmp_dir / "notepad_notes.json")

    try:
        view = NotepadView(page, config_service=cfg)  # type: ignore[arg-type]
        view.title_input.value = "架构草稿"
        view._on_title_change()
        view.editor_field.value = "## 标题\n- 第一项"
        view._on_content_change()

        saved = page._notepad_service.get_note(view._current_id)
        assert saved is not None
        assert saved["title"] == "架构草稿"
        assert "第一项" in saved["content"]

        # 切换 Markdown 预览模式
        view._on_switch_mode("preview")
        assert view.preview_container.visible is True
        assert view.editor_field.visible is False
        view._on_switch_mode("edit")
        assert view.editor_field.visible is True

        # 跨工具文本流转注入
        view.set_text("来自剪贴板的文本片段")
        assert "来自剪贴板的文本片段" in (view.editor_field.value or "")
        view.cleanup()

        # 验证 OthersView 卡片数量与 _drop_tool_map 严格 1:1 对齐且能打开 notepad
        real_cfg = ConfigService()
        real_cfg.get_data_dir = lambda: tmp_dir
        parent_box = ft.Container()
        ov = OthersView(page, real_cfg, parent_box)
        assert len(ov._feature_grid.controls) == len(ov._drop_tool_map)
        ov.open_tool("notepad")
        assert ov.current_sub_view_type == "notepad"
        assert isinstance(ov.current_sub_view, NotepadView)
        ov._restore_main_view()
    finally:
        ActiveToolsManager.reset_for_tests()


def test_clipboard_history_background_monitor_shows_in_active_tools() -> None:
    mgr = ActiveToolsManager.reset_for_tests()
    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_clip_keepalive_"))
    cfg = _IsolatedConfig(tmp_dir)
    svc = ClipboardHistoryService(cfg)  # type: ignore[arg-type]
    try:
        assert not any(x.tool_id == "others.clipboard_history" for x in mgr.snapshot())
        svc.start_monitoring(interval=2.0)
        assert svc.is_monitoring is True

        snap = mgr.snapshot()
        clip_item = next((x for x in snap if x.tool_id == "others.clipboard_history"), None)
        assert clip_item is not None
        assert clip_item.status == "running"
        assert "后台自动记录" in clip_item.detail

        # 通过活动工具面板释放时应干净停止监听线程
        assert mgr.release("others.clipboard_history") is True
        assert svc.is_monitoring is False
        assert not any(x.tool_id == "others.clipboard_history" for x in mgr.snapshot())
    finally:
        svc.stop_monitoring()
        ActiveToolsManager.reset_for_tests()


def test_macos_carbon_global_hotkey_service_registers_without_accessibility() -> None:
    if sys.platform != "darwin":
        return
    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_mac_hk_"))
    # 使用极冷门组合键避免与本机运行中的 MTools 实例冲突（Ctrl+Alt+Shift+F11 / F12）
    cfg = _IsolatedConfig(
        tmp_dir,
        {
            "ocr_hotkey_enabled": False,
            "screen_record_hotkey_enabled": False,
            "ocr_translate_hotkey_enabled": False,
            "clipboard_hotkey_enabled": True,
            "clipboard_hotkey": {"ctrl": True, "alt": True, "shift": True, "key": "F11"},
            "notepad_hotkey_enabled": True,
            "notepad_hotkey": {"ctrl": True, "alt": True, "shift": True, "key": "F12"},
        },
    )
    gh = GlobalHotkeyService(cfg)
    try:
        ok = gh.start()
        assert ok is True
        assert gh.is_running is True
    finally:
        gh.stop()
        assert gh.is_running is False


def test_clipboard_image_and_text_entries_dedup_filter_and_orphan_gc() -> None:
    import io
    from PIL import Image

    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_clip_img_"))
    cfg = _IsolatedConfig(tmp_dir)
    svc = ClipboardHistoryService(cfg)  # type: ignore[arg-type]

    txt_entry = svc.add_entry("https://github.com/example/repo")
    assert txt_entry is not None and txt_entry["kind"] == "text"

    # 创建一张 640x360 的 RGBA 截图并入库
    rgba = Image.new("RGBA", (640, 360), (40, 120, 220, 200))
    img_entry = svc.add_image_entry(rgba)
    assert img_entry is not None
    assert img_entry["kind"] == "image"
    assert img_entry["image_width"] == 640 and img_entry["image_height"] == 360
    full_p = Path(img_entry["image_path"])
    thumb_p = Path(img_entry["thumb_path"])
    assert full_p.is_file() and thumb_p.is_file()
    with Image.open(thumb_p) as th:
        assert th.size[0] <= 240 and th.size[1] <= 160

    # 推荐动作应包含 OCR / 压缩 / 裁剪 / 格式转换
    tool_ids = {a["tool_id"] for a in img_entry["actions"]}
    assert {"image.ocr", "image.compress", "image.crop", "image.format"}.issubset(tool_ids)

    # 同一张 RGB 图分别通过 PNG bytes 与 BMP bytes 入库：像素哈希去重不应产生重复条目
    rgb_sample = Image.new("RGB", (80, 60), (200, 80, 50))
    png_buf, bmp_buf = io.BytesIO(), io.BytesIO()
    rgb_sample.save(png_buf, format="PNG")
    rgb_sample.save(bmp_buf, format="BMP")
    e1 = svc.add_image_entry(png_buf.getvalue())
    e2 = svc.add_image_entry(bmp_buf.getvalue())
    assert e1 is not None and e2 is not None
    assert e1["id"] == e2["id"]
    assert len(svc.list_entries(kind="all")) == 3
    assert len(svc.list_entries(kind="image")) == 2
    assert len(svc.list_entries(kind="text")) == 1

    # 置顶与孤儿图片自动垃圾回收校验
    svc.toggle_pin(txt_entry["id"])
    assert len(svc.list_entries(kind="pinned")) == 1
    svc.delete_entry(img_entry["id"])
    assert not full_p.exists() and not thumb_p.exists()

    e2_full = Path(e2["image_path"])
    assert e2_full.exists()
    removed = svc.clear_unpinned()
    assert removed == 1
    assert not e2_full.exists()


def test_clipboard_history_view_image_preview_and_filter_switching() -> None:
    from PIL import Image
    from views.others.clipboard_history_view import ClipboardHistoryView

    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_clip_view_"))
    cfg = _IsolatedConfig(tmp_dir)
    page = _mock_page()
    page._clipboard_history_service = None

    img_file = tmp_dir / "shot.png"
    Image.new("RGB", (320, 200), (60, 140, 90)).save(img_file)
    txt_file = tmp_dir / "note.txt"
    txt_file.write_text("SELECT * FROM users WHERE id = 1;", encoding="utf-8")

    view = ClipboardHistoryView(page, config_service=cfg)  # type: ignore[arg-type]
    view.add_files([txt_file, img_file])

    # 最近导入的是图片，应自动切换到高清图片预览面板
    assert view.image_preview_box.visible is True
    assert view.detail_field.visible is False
    assert view.image_preview_ctrl.src.endswith(".png")

    # 筛选切换：仅图片 / 仅文字 / 全部
    view._on_filter_change("image")
    assert len(view.list_col.controls) == 1
    view._on_filter_change("text")
    assert len(view.list_col.controls) == 1
    view._on_filter_change("all")
    assert len(view.list_col.controls) == 2

    # 选中文本条目应切回文本编辑器
    txt_item = next(x for x in view.service.list_entries() if x["kind"] == "text")
    view._select(txt_item)
    assert view.detail_field.visible is True
    assert view.image_preview_box.visible is False
    assert "SELECT * FROM users" in (view.detail_field.value or "")
    view.cleanup()


def test_win32_64bit_popup_bindings_dib_and_win32_hotkey_registration(monkeypatch) -> None:
    import ctypes
    from ctypes import wintypes
    import struct
    from PIL import Image
    import services.global_hotkey_service as ghs_mod
    from utils.win32_popup_utils import bind_win32_popup_apis, load_bgra_thumbnail_dib

    # 1. 校验 Win32 CF_DIB 数据头格式（BITMAPINFOHEADER = 40 字节，24-bit RGB）
    rgba = Image.new("RGBA", (32, 24), (255, 0, 0, 128))
    dib = ClipboardHistoryService.pil_image_to_win32_dib_bytes(rgba)
    bi_size, bi_w, bi_h, bi_planes, bi_bitcount = struct.unpack_from("<IiiHH", dib, 0)
    assert (bi_size, bi_w, bi_h, bi_planes, bi_bitcount) == (40, 32, 24, 1, 24)

    # 2. 校验 StretchDIBits 32-bit BGRA 缩略图字节序 (B, G, R, A=255)
    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_win32_dib_"))
    p = tmp_dir / "pure_red.png"
    Image.new("RGB", (20, 10), (250, 20, 10)).save(p)
    decoded = load_bgra_thumbnail_dib(p, 54, 40)
    assert decoded is not None
    tw, th, bgra_bytes = decoded
    assert (tw, th) == (20, 10) and len(bgra_bytes) == 20 * 10 * 4
    assert list(bgra_bytes[:4]) == [10, 20, 250, 255]

    # 3. 校验 64 位指针参数不会在 DefWindowProcW / SendMessageW / SelectObject 上触发 32 位 c_int 溢出
    fake_u32, fake_g32, fake_k32 = MagicMock(), MagicMock(), MagicMock()
    bind_win32_popup_apis(fake_u32, fake_g32, fake_k32)
    ptr64 = 0x000001F4A8B2E410
    for arg_t in fake_u32.DefWindowProcW.argtypes:
        if arg_t in (wintypes.HWND, wintypes.WPARAM, wintypes.LPARAM):
            assert arg_t.from_param(ptr64) is not None
    assert fake_g32.SelectObject.argtypes[1].from_param(ptr64) is not None

    # 4. 模拟 Windows 平台 GlobalHotkeyService._start_win32 注册与消息循环派发
    registered_calls: list[tuple[int, int, int]] = []
    unregistered_ids: list[int] = []
    dispatched_ids: list[int] = []
    msg_step = [0]

    def _get_msg(msg_ptr, *_a):
        msg_step[0] += 1
        if msg_step[0] == 1:
            msg_obj = ctypes.cast(msg_ptr, ctypes.POINTER(wintypes.MSG)).contents
            msg_obj.message = 0x0312  # WM_HOTKEY
            msg_obj.wParam = GlobalHotkeyService.HOTKEY_CLIPBOARD
            return 1
        time.sleep(0.05)
        return 0  # WM_QUIT

    fake_user32 = MagicMock()
    fake_user32.PeekMessageW = MagicMock(return_value=1)
    fake_user32.RegisterHotKey = MagicMock(
        side_effect=lambda _hwnd, hid, mods, vk: (registered_calls.append((int(hid), int(mods), int(vk))), 1)[1]
    )
    fake_user32.GetMessageW = MagicMock(side_effect=_get_msg)
    fake_user32.TranslateMessage = MagicMock(return_value=1)
    fake_user32.DispatchMessageW = MagicMock(return_value=0)
    fake_user32.UnregisterHotKey = MagicMock(
        side_effect=lambda _hwnd, hid: (unregistered_ids.append(int(hid)), 1)[1]
    )
    fake_user32.PostThreadMessageW = MagicMock(return_value=1)

    fake_kernel32 = MagicMock()
    fake_kernel32.GetCurrentThreadId = MagicMock(return_value=4242)

    fake_ctypes = MagicMock()
    fake_ctypes.windll.user32 = fake_user32
    fake_ctypes.windll.kernel32 = fake_kernel32
    fake_ctypes.c_ssize_t = ctypes.c_ssize_t
    fake_ctypes.c_int = ctypes.c_int
    fake_ctypes.POINTER = ctypes.POINTER
    fake_ctypes.byref = ctypes.byref

    monkeypatch.setattr(ghs_mod, "ctypes", fake_ctypes)
    monkeypatch.setattr(ghs_mod, "wintypes", wintypes)
    monkeypatch.setattr(ghs_mod.sys, "platform", "win32")

    cfg = _IsolatedConfig(tmp_dir)
    gh = GlobalHotkeyService(cfg)
    gh.set_callback(GlobalHotkeyService.HOTKEY_CLIPBOARD, lambda: dispatched_ids.append(1004))
    assert gh.start() is True
    deadline = time.time() + 1.0
    while not dispatched_ids and time.time() < deadline:
        time.sleep(0.02)
    gh.stop()

    reg_map = {hid: (mods, vk) for hid, mods, vk in registered_calls}
    # MOD_NOREPEAT(0x4000) | MOD_CTRL(0x0002) | MOD_SHIFT(0x0004) == 0x4006
    assert reg_map[GlobalHotkeyService.HOTKEY_CLIPBOARD] == (0x4006, 0x56)
    assert reg_map[GlobalHotkeyService.HOTKEY_NOTEPAD] == (0x4006, 0x4E)
    assert dispatched_ids == [1004]
    assert GlobalHotkeyService.HOTKEY_CLIPBOARD in unregistered_ids
    assert GlobalHotkeyService.HOTKEY_NOTEPAD in unregistered_ids


def test_popup_filter_formatting_and_macos_native_classes() -> None:
    from utils.clipboard_popup import _ensure_macos_classes, _format_item_lines, filter_popup_items
    from utils.notepad_popup import _ensure_macos_notepad_classes

    items = [
        {"id": "1", "kind": "text", "content": "hello world", "pinned": False, "created_at": "2026-12-08 11:30:00", "actions": [{"tool_id": "dev.llm_token", "label": "估算 Token"}]},
        {"id": "2", "kind": "image", "content": "图片 800 × 600", "image_width": 800, "image_height": 600, "image_bytes": 51200, "pinned": True, "created_at": "2026-12-08 11:35:00"},
    ]
    assert [x["id"] for x in filter_popup_items(items, "", "all")] == ["2", "1"]
    assert [x["id"] for x in filter_popup_items(items, "", "image")] == ["2"]
    assert [x["id"] for x in filter_popup_items(items, "", "text")] == ["1"]
    assert [x["id"] for x in filter_popup_items(items, "图片", "all")] == ["2"]

    t_main, t_sub = _format_item_lines(items[0])
    assert t_main == "hello world" and "估算 Token" not in t_sub
    i_main, i_sub = _format_item_lines(items[1])
    assert "800 × 600" in i_main and "50.0 KB" in i_sub

    if sys.platform == "darwin":
        clip_classes = _ensure_macos_classes()
        assert len(clip_classes) == 6
        # RootCls 与 TopBarCls 均实现 mouseDown_ 窗口拖拽
        assert hasattr(clip_classes[1], "mouseDown_")
        assert hasattr(clip_classes[2], "mouseDown_")
        np_classes = _ensure_macos_notepad_classes()
        assert len(np_classes) == 3
        assert hasattr(np_classes[1], "mouseDown_")


def test_wechat_image_path_recognition_and_legacy_path_conversion() -> None:
    from PIL import Image
    from views.others.clipboard_history_view import ClipboardHistoryView

    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_wx_clip_"))
    wx_dir = tmp_dir / "xwechat_files" / "wxid_demo" / "temp" / "RWTemp" / "2026-12"
    wx_dir.mkdir(parents=True, exist_ok=True)
    wx_jpg = wx_dir / "284e59be9ed5d330b757b0d425e1d9bf.jpg"
    Image.new("RGB", (300, 200), (80, 160, 240)).save(wx_jpg, format="JPEG")

    normal_png = tmp_dir / "code_asset.png"
    Image.new("RGB", (64, 64), (20, 40, 60)).save(normal_png, format="PNG")

    # 微信 RWTemp 路径即使作为纯文本出现也应自动识别为待采集图片
    assert ClipboardHistoryService._extract_image_path_from_text(str(wx_jpg), allow_any_existing_path=False) == wx_jpg
    # 普通目录图片路径：纯文本复制时不误判，附带 file-url / CF_HDROP 时正确识别为图片
    assert ClipboardHistoryService._extract_image_path_from_text(str(normal_png), allow_any_existing_path=False) is None
    assert ClipboardHistoryService._extract_image_path_from_text(str(normal_png), allow_any_existing_path=True) == normal_png

    # 历史旧路径记录在视图中可一键转为真正的图片条目
    cfg = _IsolatedConfig(tmp_dir)
    page = _mock_page()
    page._clipboard_history_service = None
    view = ClipboardHistoryView(page, config_service=cfg)  # type: ignore[arg-type]
    old_txt_entry = view.service.add_entry(str(wx_jpg))
    assert old_txt_entry is not None
    view._select(old_txt_entry)
    view._convert_path_entry_to_image(wx_jpg)
    entries = view.service.list_entries()
    assert len(entries) == 1 and entries[0]["kind"] == "image"
    assert entries[0]["image_width"] == 300 and entries[0]["image_height"] == 200
    view.cleanup()


def _rects_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def test_floating_popup_drag_bar_never_overlaps_buttons() -> None:
    from utils.clipboard_popup import compute_clipboard_topbar_layout
    from utils.notepad_popup import compute_notepad_topbar_layout

    # 1. 剪贴板浮窗（macOS 392px & Windows 416px@1x / 1.5x）
    for width, scale, pad_x in ((392.0, 1.0, 0.0), (416.0, 1.0, 12.0), (624.0, 1.5, 18.0)):
        layout = compute_clipboard_topbar_layout(width, scale=scale, pad_x=pad_x)
        grip = layout["grip"]
        others = [layout["title"], layout["ap_btn"], layout["pin_btn"], layout["open_btn"]]
        for rc in others:
            assert not _rects_overlap(grip, rc), f"grip {grip} overlapped {rc}"
            assert grip[3] < rc[1], f"grip bottom {grip[3]} must sit strictly above {rc[1]}"
        keys = list(layout.keys())
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                assert not _rects_overlap(layout[keys[i]], layout[keys[j]]), (
                    f"clipboard topbar elements overlapped: {keys[i]} vs {keys[j]}"
                )

    # 2. 随手记事本浮窗（1x & 1.5x）
    for width, scale in ((440.0, 1.0), (660.0, 1.5)):
        layout = compute_notepad_topbar_layout(width, scale=scale)
        grip = layout["grip"]
        for k, rc in layout.items():
            if k == "grip":
                continue
            assert not _rects_overlap(grip, rc), f"notepad grip overlapped {k}"
            assert grip[3] < rc[1]
        keys = list(layout.keys())
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                assert not _rects_overlap(layout[keys[i]], layout[keys[j]]), (
                    f"notepad topbar elements overlapped: {keys[i]} vs {keys[j]}"
                )


def test_macos_permissions_module_and_flow(monkeypatch) -> None:
    import tomllib
    from utils import macos_permissions as mp

    # 1. 宿主进程诊断与全量 7 大权限列表结构完整
    info = mp.get_responsible_app_info()
    assert isinstance(info.get("hint"), str) and len(info["hint"]) > 5
    assert "executable_name" in info and "is_dev" in info

    perms = mp.get_all_macos_permissions()
    assert [p["key"] for p in perms] == [
        "screen_recording",
        "accessibility",
        "camera",
        "microphone",
        "automation",
        "local_network",
        "full_disk_access",
        "notifications",
    ]
    for p in perms:
        assert p.get("tools") and p.get("detail") and p["pane"] in mp.PRIVACY_URLS
    auto_item = next(p for p in perms if p["key"] == "automation")
    assert auto_item["action_label"] == "请求授权"

    # 1b. macOS PyObjC AVCaptureDevice Block 回调元数据注册校验（防止 TypeError: Argument 3 is a block, but no signature available）
    if sys.platform == "darwin":
        cls = mp._get_av_capture_device_cls()
        assert cls is not None
        assert mp._AV_CAPTURE_METADATA_REGISTERED is True

    # 2. 自动化错误码检测
    assert mp.is_automation_error("execution error: Not authorized to send Apple events to Terminal. (-1743)") is True
    assert mp.is_automation_error("ok") is False

    # 3. 非 macOS 平台安全返回 True / False 无副作用
    monkeypatch.setattr(mp.sys, "platform", "win32")
    assert mp.is_accessibility_trusted() is True
    assert mp.is_post_event_granted() is True
    assert mp.can_auto_paste_macos() is True
    assert mp.is_screen_recording_granted() is True
    assert mp.is_camera_granted() is True
    assert mp.get_camera_status() == "authorized"
    assert mp.is_microphone_granted() is True
    assert mp.get_microphone_status() == "authorized"
    assert mp.get_automation_status() == "authorized"
    assert mp.request_automation_permission() is True
    assert mp.is_full_disk_access_granted() is True
    assert mp.open_system_privacy_pane("accessibility") is False

    # 4. macOS 未授权时 request_accessibility_permission 同时触发 PostEvent + AX Prompt 并打开设置
    monkeypatch.setattr(mp.sys, "platform", "darwin")
    calls: list[str] = []
    monkeypatch.setattr(mp, "can_auto_paste_macos", lambda: False)
    monkeypatch.setattr(mp, "_request_post_event_access", lambda: calls.append("post_event") or False)
    monkeypatch.setattr(mp, "_prompt_ax_trusted_with_options", lambda: calls.append("ax_prompt") or False)
    monkeypatch.setattr(mp, "open_system_privacy_pane", lambda pane: calls.append(f"open:{pane}") or True)
    assert mp.request_accessibility_permission(open_settings=True) is False
    assert calls == ["post_event", "ax_prompt", "open:accessibility"]

    # 4b. request_automation_permission 在 not_determined 时主动传 ask_user=True 触发系统 TCC 弹窗
    calls.clear()
    auto_ask_flags: list[bool] = []

    def _fake_det_auto(bid: str = "com.apple.Terminal", *, ask_user: bool = False) -> str:
        auto_ask_flags.append(ask_user)
        return "denied" if ask_user else "not_determined"

    monkeypatch.setattr(mp, "_determine_automation_permission", _fake_det_auto)
    assert mp.request_automation_permission(open_settings=True) is False
    assert True in auto_ask_flags
    assert calls == ["open:automation"]

    # 5. request_macos_permission 统一分发（local_network / login_items 等面板跳转）
    calls.clear()
    mp.request_macos_permission("local_network", open_settings=True)
    mp.request_macos_permission("login_items", open_settings=True)
    assert calls == ["open:local_network", "open:login_items"]

    # 6. 校验 pyproject.toml 中 macOS Info.plist 权限声明与 Hardened Runtime entitlements 完整可解析
    pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    mac_info = data["tool"]["flet"]["macos"]["info"]
    mac_ent = data["tool"]["flet"]["macos"]["entitlement"]
    for req_key in (
        "NSCameraUsageDescription",
        "NSMicrophoneUsageDescription",
        "NSAppleEventsUsageDescription",
        "NSLocalNetworkUsageDescription",
        "NSDesktopFolderUsageDescription",
        "NSDocumentsFolderUsageDescription",
        "NSDownloadsFolderUsageDescription",
    ):
        assert req_key in mac_info and len(mac_info[req_key]) > 8
    assert mac_ent.get("com.apple.security.device.camera") is True
    assert mac_ent.get("com.apple.security.device.audio-input") is True
    assert mac_ent.get("com.apple.security.automation.apple-events") is True
    assert mac_ent.get("com.apple.security.network.server") is True


def test_macos_drag_permission_helper_layout_and_conflict_detection(monkeypatch, tmp_path: Path) -> None:
    import plistlib
    from utils import macos_permissions as mp
    from utils.macos_permission_helper import compute_perm_helper_layout

    # 1. 悬浮拖入授权助手所有区域严格零重叠（1/2 张拖拽卡 × 有/无冲突告警）
    for target_count in (1, 2):
        for has_conflict in (False, True):
            lay = compute_perm_helper_layout(344.0, target_count=target_count, has_conflict=has_conflict)
            boxes: list[tuple[str, tuple[float, float, float, float]]] = [
                ("grip", lay["grip"]),
                ("title", lay["title"]),
                ("close_btn", lay["close_btn"]),
                ("tab_bar", lay["tab_bar"]),
                ("status_pill", lay["status_pill"]),
                ("tip_box", lay["tip_box"]),
                ("btn_open", lay["btn_open"]),
                ("btn_reset", lay["btn_reset"]),
                ("btn_finder", lay["btn_finder"]),
            ]
            for idx, c_rc in enumerate(lay["cards"]):
                boxes.append((f"card_{idx}", c_rc))
            if lay["conflict_box"] is not None:
                boxes.append(("conflict_box", lay["conflict_box"]))

            # 顶部抓手带严格位于标题与关闭按钮之上
            assert lay["grip"][3] < lay["title"][1]
            assert lay["grip"][3] < lay["close_btn"][1]
            for i in range(len(boxes)):
                for j in range(i + 1, len(boxes)):
                    assert not _rects_overlap(boxes[i][1], boxes[j][1]), (
                        f"perm helper overlap: {boxes[i][0]} vs {boxes[j][0]}"
                    )

    # 2. 同名/旧版应用包元信息解析（兼容其他开发者同名应用与旧版 MTools 识别）
    other_app = tmp_path / "MTools.app"
    (other_app / "Contents").mkdir(parents=True)
    (other_app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleDisplayName": "MTools",
                "CFBundleIdentifier": "com.othervendor.mtools",
                "CFBundleShortVersionString": "1.0.0",
                "CFBundleVersion": "10",
            }
        )
    )
    meta = mp.inspect_app_bundle(other_app)
    assert meta is not None
    assert meta["bundle_id"] == "com.othervendor.mtools"
    assert meta["version"] == "1.0.0"

    # 3. reset_macos_tcc_permission 安全约束：永远显式携带 bundle_id，不全局清空其他应用权限
    recorded_cmds: list[list[str]] = []

    class _FakeCompleted:
        returncode = 0
        stdout = ""
        stderr = ""

    with monkeypatch.context() as mac:
        mac.setattr(mp.sys, "platform", "darwin")
        mac.setattr(mp.os.path, "exists", lambda p: True)
        mac.setattr(mp.subprocess, "run", lambda cmd, **kw: recorded_cmds.append(list(cmd)) or _FakeCompleted())
        ok, msg = mp.reset_macos_tcc_permission("accessibility")
    assert ok is True and mp.MTOOLS_BUNDLE_ID in msg
    assert recorded_cmds and recorded_cmds[-1][-2:] == ["Accessibility", mp.MTOOLS_BUNDLE_ID]

    # 4. macOS 下校验原生拖入授权助手 PyObjC 类注册与 NSDraggingSource 协议
    if sys.platform == "darwin":
        from utils.macos_permission_helper import _ensure_macos_helper_classes
        from views.settings_view import SettingsView

        p_cls, bg_cls, card_cls, ctrl_cls = _ensure_macos_helper_classes()
        assert hasattr(card_cls, "draggingSession_sourceOperationMaskForDraggingContext_")
        assert hasattr(card_cls, "mouseDownCanMoveWindow")
        assert len(mp.get_drag_authorization_targets()) >= 1

        # 校验设置页已将「系统权限」提升为独立顶级标签页（使用自适应防挤压分段标签栏）
        page = _mock_page()
        cfg = _IsolatedConfig(tmp_path / "cfg")
        sv = SettingsView(page, cfg)
        tab_labels = [lbl for _k, lbl, _ic in sv.settings_tabs._items]
        assert "系统权限" in tab_labels
        sec = sv._build_macos_permissions_section()
        assert sec is not None and len(sv._mac_perm_list_col.controls) == 8


def test_unified_workspace_controls_switch_textfield_dropdown() -> None:
    from components.workspace_ui import (
        WORKSPACE_CONTROL_HEIGHT,
        WorkspaceSwitch,
        workspace_dropdown,
        workspace_switch,
        workspace_text_field,
    )

    # 1. WorkspaceSwitch 紧凑尺寸（34×20 轨道 + 1px 恒定内缩边框 + 14×14 垂直水平同心圆点）及与 ft.Switch 完全兼容的交互 API
    changed: list[bool] = []
    sw = workspace_switch(label="启用加速", value=False, on_change=lambda e: changed.append(bool(e.control.value)))
    assert isinstance(sw, WorkspaceSwitch)
    assert sw._track.width == 34 and sw._track.height == 20
    # 校验关闭态 1px 边框内盒 (32×18) 下圆球严格垂直居中（上下留白均为 2px，不贴底边）
    assert sw._track.border is not None and sw._track.border.top.width == 1
    inner_h = sw._track.height - 2 * int(sw._track.border.top.width)
    inner_w = sw._track.width - 2 * int(sw._track.border.left.width)
    assert sw._thumb.top == (inner_h - sw._thumb.height) / 2 == 2
    assert sw._thumb.left == 2
    assert sw.value is False and sw.label == "启用加速"
    sw.label = "新标签"
    assert sw.label == "新标签" and sw._label_ctrl.value == "新标签"
    sw._handle_click()
    assert sw.value is True and changed == [True]
    # 开启态同样保持 1px 同色边框，确保切换动画期间内盒原点零跳变且右侧留白同为 2px
    assert sw._track.border is not None and sw._track.border.top.width == 1
    assert inner_w - (sw._thumb.left + sw._thumb.width) == 2
    sw.disabled = True
    sw._handle_click()
    assert sw.value is True and changed == [True]

    # 2. 单行 workspace_text_field 通过统一 vertical=13 内边距与 label_style.size=13 对齐 36px 实绘边框（空/非空一致不塌陷）
    tf_labeled = workspace_text_field(label="默认终端模拟器（可选）", value="")
    assert tf_labeled.size_constraints is None
    assert tf_labeled.label_style is not None and tf_labeled.label_style.size == 13
    assert tf_labeled.content_padding == ft.Padding.symmetric(horizontal=12, vertical=13)
    tf_plain = workspace_text_field(hint_text="搜索...", value="")
    assert tf_plain.size_constraints is not None
    assert tf_plain.size_constraints.min_height == WORKSPACE_CONTROL_HEIGHT
    assert tf_plain.size_constraints.max_height == WORKSPACE_CONTROL_HEIGHT
    assert tf_plain.content_padding == ft.Padding.symmetric(horizontal=12, vertical=13)

    # 3. workspace_dropdown 短选项列表不强制固定 320px 菜单高度（消除菜单底部大块空白），长列表才滚动限高
    dd_short = workspace_dropdown(
        label="适配方式",
        value="cover",
        options=[ft.dropdown.Option("cover", "居中裁剪"), ft.dropdown.Option("contain", "留白填充")],
    )
    assert dd_short.menu_height is None
    dd_long = workspace_dropdown(
        label="按键",
        value="A",
        options=[ft.dropdown.Option(chr(65 + i), chr(65 + i)) for i in range(15)],
    )
    assert dd_long.menu_height == 300


def test_title_bar_active_tools_chip_is_compact() -> None:
    from components.custom_title_bar import CustomTitleBar
    from services.active_tools_service import ActiveToolInfo

    page = _mock_page()
    cfg = _IsolatedConfig(Path(tempfile.mkdtemp(prefix="mt_titlebar_")))
    tb = CustomTitleBar(page, cfg)
    assert tb.active_tools_chip.height is not None and tb.active_tools_chip.height <= 20
    assert tb.active_tools_label.size == 10

    # 单个后台运行工具（无进度）：不再带冗余「运行中 · 」前缀
    clip_info = ActiveToolInfo(
        tool_id="others.clipboard_history",
        name="剪贴板历史",
        category="其他工具",
        icon="CONTENT_PASTE",
        status="running",
        detail="后台监听中",
    )
    tb.set_active_tools([clip_info])
    assert tb.active_tools_chip.visible is True
    assert tb.active_tools_label.value == "剪贴板历史"
    assert "剪贴板历史" in (tb.active_tools_chip.tooltip or "")

    # 单个带进度工具：紧凑展示「名称 进度%」
    vid_info = ActiveToolInfo(
        tool_id="video.enhance",
        name="视频增强",
        category="媒体处理",
        icon="AUTO_FIX_HIGH",
        status="running",
        detail="超分中",
        progress=0.42,
    )
    tb.set_active_tools([vid_info])
    assert tb.active_tools_label.value == "视频增强 42%"

    # 多个运行工具：紧凑展示「2 运行中」
    tb.set_active_tools([clip_info, vid_info])
    assert tb.active_tools_label.value == "2 运行中"
    assert "剪贴板历史" in (tb.active_tools_chip.tooltip or "")
    assert "视频增强" in (tb.active_tools_chip.tooltip or "")
