# -*- coding: utf-8 -*-
"""全局工具保活管理器、分类视图保留/复用、FeatureCard 运行徽章、标题栏胶囊及活动面板回归测试。"""

from __future__ import annotations

from pathlib import Path
import tempfile
from unittest.mock import MagicMock

import flet as ft

from components.active_tools_panel import close_active_tools_panel, toggle_active_tools_panel
from components.custom_title_bar import CustomTitleBar
from components.feature_card import FeatureCard, iter_live_cards
from services.active_tools_service import ActiveToolInfo, ActiveToolsManager
from services.config_service import ConfigService
from services.encoding_service import EncodingService
from services.github_accel_service import LocalGithubAccelProxy
from views.dev_tools.dev_tools_view import DevToolsView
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
    return p


class _FakeBusyView:
    def __init__(self, *, processing: bool = True) -> None:
        self.is_processing = processing
        self.cleanup = MagicMock()


def test_fake_busy_vs_idle_view_retention_and_completion() -> None:
    mgr = ActiveToolsManager.reset_for_tests()
    try:
        busy_view = _FakeBusyView(processing=True)
        assert mgr.try_retain(None, "media", "video_enhance", busy_view, None) is True
        snap = mgr.snapshot()
        assert len(snap) == 1
        assert snap[0].tool_id == "video.enhance"
        assert snap[0].status == "running"
        assert busy_view.cleanup.call_count == 0

        # 任务在后台结束后自动转为 done（「已完成」）且依然可查看，直到用户释放
        busy_view.is_processing = False
        snap_done = mgr.refresh_now(force=True)
        assert len(snap_done) == 1
        assert snap_done[0].tool_id == "video.enhance"
        assert snap_done[0].status == "done"

        assert mgr.release("video.enhance") is True
        assert busy_view.cleanup.call_count == 1
        assert mgr.snapshot() == []

        # 空闲且未固定的视图不会被保活
        idle_view = _FakeBusyView(processing=False)
        assert mgr.try_retain(None, "media", "video_enhance", idle_view, None) is False
        assert mgr.snapshot() == []
    finally:
        ActiveToolsManager.reset_for_tests()


def test_pinning_idle_view_retains_and_unpinning_releases() -> None:
    mgr = ActiveToolsManager.reset_for_tests()
    try:
        idle_view = _FakeBusyView(processing=False)
        mgr.set_pinned("others.unit_calc", True)
        assert mgr.is_pinned("others.unit_calc") is True
        assert mgr.try_retain(None, "others", "unit_calc", idle_view, None) is True

        snap = mgr.snapshot()
        assert len(snap) == 1
        assert snap[0].tool_id == "others.unit_calc"
        assert snap[0].status == "pinned"
        assert idle_view.cleanup.call_count == 0

        mgr.set_pinned("others.unit_calc", False)
        assert mgr.is_pinned("others.unit_calc") is False
        assert idle_view.cleanup.call_count == 1
        assert mgr.snapshot() == []
    finally:
        ActiveToolsManager.reset_for_tests()


def test_devtools_local_server_keepalive_reuse_and_release() -> None:
    mgr = ActiveToolsManager.reset_for_tests()
    page = _mock_page()
    cfg = ConfigService()
    cfg.get_data_dir = lambda: Path(tempfile.mkdtemp(prefix="mt_keepalive_dev_"))
    parent_box = ft.Container()
    try:
        dv = DevToolsView(page, cfg, EncodingService(), parent_box)
        dv.open_tool("local_server")
        srv_view = dv.local_server_view
        assert srv_view is not None

        # 模拟静态服务器处于运行中（不绑定真实端口）
        srv_view.server = MagicMock()
        srv_view.server.is_running = True
        srv_view.server.port = 18080

        dv._back_to_main()
        assert dv.local_server_view is srv_view
        assert dv.current_sub_view is None
        srv_view.server.stop.assert_not_called()
        assert any(item.tool_id == "dev.local_server" and item.status == "running" for item in mgr.snapshot())

        # 重开直接复用同一视图实例
        dv.open_tool("local_server")
        assert dv.local_server_view is srv_view
        assert dv.current_sub_view is srv_view

        # 退回分类后点击释放：停止服务并清理视图引用
        dv._back_to_main()
        assert mgr.release("dev.local_server") is True
        assert dv.local_server_view is None
        srv_view.server.stop.assert_called_once()
    finally:
        ActiveToolsManager.reset_for_tests()


def test_others_view_pinned_unit_calc_is_reused_across_switches() -> None:
    mgr = ActiveToolsManager.reset_for_tests()
    page = _mock_page()
    cfg = ConfigService()
    cfg.get_data_dir = lambda: Path(tempfile.mkdtemp(prefix="mt_keepalive_oth_"))
    parent_box = ft.Container()
    try:
        mgr.set_pinned("others.unit_calc", True)
        ov = OthersView(page, cfg, parent_box)
        ov.open_tool("unit_calc")
        unit_first = ov.current_sub_view
        assert unit_first is not None

        # 切换到未固定的 system_monitor 再返回打开 unit_calc，应复用原 unit_calc 实例
        ov.open_tool("system_monitor")
        assert ov.current_sub_view is not unit_first
        assert any(item.tool_id == "others.unit_calc" for item in mgr.snapshot())

        ov.open_tool("unit_calc")
        assert ov.current_sub_view is unit_first
        assert getattr(unit_first, "_disposed", False) is False
    finally:
        mgr.set_pinned("others.unit_calc", False)
        ActiveToolsManager.reset_for_tests()


def test_feature_card_running_badge_and_title_bar_panel() -> None:
    mgr = ActiveToolsManager.reset_for_tests()
    page = _mock_page()
    cfg = ConfigService()
    try:
        card = FeatureCard(
            icon=ft.Icons.AUTO_FIX_HIGH,
            title="视频增强",
            description="超分降噪",
            tool_id="video.enhance",
        )
        assert card in iter_live_cards()
        assert card._run_badge.visible is False

        info = ActiveToolInfo(
            tool_id="video.enhance",
            name="视频增强",
            category="媒体处理",
            icon="AUTO_FIX_HIGH",
            status="running",
            detail="正在超分",
            progress=0.42,
            is_busy=True,
        )
        card.set_running_state(info, update=False)
        assert card._run_badge.visible is True
        assert "42%" in (card._run_label.value or "")

        card.set_running_state(None, is_pinned=False, update=False)
        assert card._run_badge.visible is False

        # 验证标题栏活动工具胶囊与悬浮管理面板开关
        title_bar = CustomTitleBar(page, cfg)
        title_bar.set_active_tools([info])
        assert title_bar.active_tools_chip.visible is True
        assert "视频增强" in (title_bar.active_tools_label.value or "")

        toggle_active_tools_panel(page)
        assert getattr(page, "_active_tools_overlay", None) is not None
        close_active_tools_panel(page)
        assert getattr(page, "_active_tools_overlay", None) is None
    finally:
        ActiveToolsManager.reset_for_tests()


def test_builtin_provider_github_accel_snapshot_and_release() -> None:
    mgr = ActiveToolsManager.reset_for_tests()
    proxy = LocalGithubAccelProxy.instance()
    try:
        proxy.start("127.0.0.1", 0)
        assert proxy.is_running is True

        snap = mgr.snapshot()
        assert any(item.tool_id == "dev.github_accel" and item.status == "running" for item in snap)

        assert mgr.release("dev.github_accel") is True
        assert proxy.is_running is False
        assert not any(item.tool_id == "dev.github_accel" for item in mgr.snapshot())
    finally:
        if proxy.is_running:
            proxy.stop()
        ActiveToolsManager.reset_for_tests()


def test_release_while_displayed_does_not_re_retain() -> None:
    mgr = ActiveToolsManager.reset_for_tests()
    try:
        busy_view = _FakeBusyView(processing=True)

        class _FakeCategoryView:
            def __init__(self) -> None:
                self.current_sub_view = busy_view
                self.sub_view_attr = busy_view

            def _back_to_main(self) -> None:
                if self.current_sub_view is not None:
                    if mgr.try_retain(self, "media", "video_enhance", self.current_sub_view, "sub_view_attr"):
                        self.current_sub_view = None
                        return
                    self.current_sub_view.cleanup()
                    self.sub_view_attr = None
                    self.current_sub_view = None

        fake_cv = _FakeCategoryView()
        assert mgr.try_retain(fake_cv, "media", "video_enhance", busy_view, "sub_view_attr") is True
        # 模拟重新打开，视图此刻正显示在屏幕上
        fake_cv.current_sub_view = busy_view

        assert mgr.release("video.enhance") is True
        assert busy_view.cleanup.call_count == 1
        assert fake_cv.current_sub_view is None
        assert fake_cv.sub_view_attr is None
        assert mgr.snapshot() == []
    finally:
        ActiveToolsManager.reset_for_tests()
