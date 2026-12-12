# -*- coding: utf-8 -*-
"""统一的现代化软件更新弹窗组件。

供启动自动检测与「设置 -> 关于与更新」共用，具备：
- 自适应紧凑尺寸（避免在 700px/600px 窗口或高缩放比例下撑爆屏幕或遮挡底部按钮）
- 顶部信息胶囊（版本对比、平台/CUDA 变体标签、安装包精确大小、发布时间）
- 三阶段步骤指示（下载更新包 -> 校验与解压 -> 替换并重启）
- UI 刷新节流（~8 FPS）、平滑实时网速（MB/s / KB/s）与预计剩余时间（ETA）
- 支持随时取消下载并自动清理临时文件，支持备用直链自动回退
"""

from __future__ import annotations

import asyncio
import threading
import time
import webbrowser
from typing import Optional

import flet as ft
import httpx

from components.workspace_ui import status_pill
from constants import (
    APP_VERSION,
    BORDER_RADIUS_MEDIUM,
    DOWNLOAD_URL_CHINA,
    DOWNLOAD_URL_GITHUB,
)
from services.auto_updater import AutoUpdater, UpdateCancelledError
from services.update_service import (
    UpdateInfo,
    UpdateService,
    format_package_size,
)
from utils import logger, request_admin_restart


def format_eta_seconds(seconds: float) -> str:
    """将剩余秒数格式化为简短中文预计时间。"""
    if seconds < 0 or seconds > 86400:
        return ""
    sec = int(round(seconds))
    if sec <= 1:
        return "即将完成"
    if sec < 60:
        return f"剩余约 {sec} 秒"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"剩余约 {mins} 分 {rem:02d} 秒" if rem else f"剩余约 {mins} 分钟"
    hrs, mins = divmod(mins, 60)
    return f"剩余约 {hrs} 小时 {mins} 分"


def format_transfer_speed(bytes_per_sec: float) -> str:
    """将字节每秒格式化为网速文本。"""
    if bytes_per_sec <= 0:
        return ""
    if bytes_per_sec >= 1024 * 1024:
        return f"{bytes_per_sec / (1024 * 1024):.1f} MB/s"
    if bytes_per_sec >= 1024:
        return f"{bytes_per_sec / 1024:.0f} KB/s"
    return f"{int(bytes_per_sec)} B/s"


def compute_adaptive_update_dialog_dims(
    page: Optional[ft.Page],
    release_notes: str,
) -> tuple[int, int]:
    """根据当前窗口尺寸与更新日志长度计算紧凑且不溢出的 (内容宽度, 日志滚动区高度)。"""
    win_w = 1070.0
    win_h = 700.0
    if page is not None:
        win_obj = getattr(page, "window", None)
        raw_w = getattr(win_obj, "width", None) or getattr(page, "width", None)
        raw_h = getattr(win_obj, "height", None) or getattr(page, "height", None)
        try:
            if raw_w and float(raw_w) > 200:
                win_w = float(raw_w)
            if raw_h and float(raw_h) > 200:
                win_h = float(raw_h)
        except (TypeError, ValueError):
            pass

    dialog_w = max(420, min(int(win_w - 180), 530))
    # 预留标题、信息胶囊、展开后的进度面板以及底部操作栏空间，确保 600px 最小窗口下也不裁切按钮
    max_notes_h = max(125, min(int(win_h - 355), 220))
    lines = [ln for ln in (release_notes or "").splitlines() if ln.strip()]
    if len(lines) <= 4 and len(release_notes or "") < 180:
        notes_h = min(max_notes_h, max(96, len(lines) * 26 + 34))
    else:
        notes_h = max_notes_h
    return dialog_w, notes_h


def _show_admin_required_dialog(page: ft.Page) -> None:
    """当安装目录受系统保护（如 C:\\Program Files）且当前非管理员时引导提权重启。"""
    admin_dialog = ft.AlertDialog(
        modal=True,
        title=ft.Row(
            [
                ft.Icon(ft.Icons.ADMIN_PANEL_SETTINGS_OUTLINED, size=20, color=ft.Colors.AMBER),
                ft.Text("需要管理员权限", size=16, weight=ft.FontWeight.W_600),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        content=ft.Container(
            width=420,
            content=ft.Column(
                controls=[
                    ft.Text(
                        "当前安装目录受系统写入保护，自动更新需要管理员权限才能替换程序文件。",
                        size=13,
                    ),
                    ft.Text(
                        "点击下方按钮将以管理员身份自动重启应用，随后即可一键完成更新。",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                tight=True,
                spacing=6,
            ),
        ),
        actions=[
            ft.TextButton("取消", on_click=lambda _: page.pop_dialog()),
            ft.FilledButton(
                "以管理员身份重启",
                icon=ft.Icons.ADMIN_PANEL_SETTINGS,
                on_click=lambda _: request_admin_restart(),
            ),
        ],
        actions_alignment=ft.MainAxisAlignment.END,
        shape=ft.RoundedRectangleBorder(radius=12),
    )
    page.show_dialog(admin_dialog)


def _trigger_graceful_update_exit(page: Optional[ft.Page]) -> None:
    """触发主界面优雅关闭（不缩入托盘，保存窗口几何状态并销毁原生窗口）。"""
    if page is None:
        return
    main_view = (
        getattr(page, "_main_view_instance", None)
        or getattr(page, "_main_view", None)
        or getattr(page, "main_view", None)
    )
    title_bar = getattr(main_view, "title_bar", None) if main_view is not None else None
    if title_bar is not None:
        title_bar._close_window(None, force=True)
    else:
        page.run_task(page.window.destroy)


def show_update_dialog(
    page: ft.Page,
    update_info: UpdateInfo,
    config_service=None,
    *,
    allow_skip: bool = False,
) -> Optional[ft.AlertDialog]:
    """打开统一的软件更新对话框。

    Args:
        page: Flet 页面实例
        update_info: 检测到的新版本信息
        config_service: 配置服务（用于记录「跳过此版」）
        allow_skip: 启动自动提示时为 True（显示「跳过此版 / 稍后」），设置页手动打开时为 False
    """
    if page is None:
        return None

    # 防止启动自动检测与用户手动点击同时弹出多层更新框（兼容 unittest.mock.Mock，仅精确匹配布尔 True）
    if getattr(page, "_mtools_update_dialog_open", None) is True:
        return None

    curr_ver = (getattr(update_info, "current_version", None) or APP_VERSION).lstrip("vV")
    latest_ver = (getattr(update_info, "latest_version", None) or "").lstrip("vV") or curr_ver
    ver_tag = f"v{latest_ver}"
    release_notes = (getattr(update_info, "release_notes", None) or "").strip() or "暂无更新说明"
    platform_label = getattr(update_info, "platform_label", None) or UpdateService.get_friendly_platform_label()
    download_url = getattr(update_info, "download_url", None)
    raw_download_url = getattr(update_info, "raw_download_url", None)
    release_url = getattr(update_info, "release_url", None)
    published_at = getattr(update_info, "published_at", None)
    dialog_w, notes_h = compute_adaptive_update_dialog_dims(page, release_notes)

    is_incremental = bool(getattr(update_info, "is_incremental", False))
    patch_sha256 = getattr(update_info, "patch_sha256", None)
    full_download_url = getattr(update_info, "full_download_url", None)
    raw_full_download_url = getattr(update_info, "raw_full_download_url", None)
    full_asset_size = int(getattr(update_info, "full_asset_size", 0) or 0)

    known_size = int(getattr(update_info, "asset_size", 0) or 0)
    if is_incremental and known_size > 0:
        size_label_str = f"⚡ 增量包 {format_package_size(known_size)}"
    elif known_size > 0:
        size_label_str = f"包大小 {format_package_size(known_size)}"
    else:
        size_label_str = "包大小 待探测"

    size_pill_holder = ft.Container(
        content=status_pill(size_label_str, tone="ok" if known_size > 0 else "neutral")
    )

    meta_pills: list[ft.Control] = [
        status_pill(f"v{curr_ver} → v{latest_ver}", tone="info"),
        status_pill(platform_label, tone="neutral"),
    ]
    if download_url:
        meta_pills.append(size_pill_holder)
    saved_pill_holder = ft.Container(
        visible=bool(is_incremental and full_asset_size > known_size > 0),
        content=status_pill(
            f"免下完整包 {format_package_size(full_asset_size)}",
            tone="neutral",
        ) if (is_incremental and full_asset_size > 0) else None,
    )
    if is_incremental and full_asset_size > 0:
        meta_pills.append(saved_pill_holder)

    # 三阶段指示器
    def _build_stage_item(label: str) -> tuple[ft.Icon, ft.Text, ft.Row]:
        ic = ft.Icon(ft.Icons.RADIO_BUTTON_UNCHECKED, size=13, color=ft.Colors.OUTLINE)
        tx = ft.Text(label, size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        return ic, tx, ft.Row([ic, tx], spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    st1_ic, st1_tx, st1_row = _build_stage_item("1. 下载安装包")
    st2_ic, st2_tx, st2_row = _build_stage_item("2. 校验与解压")
    st3_ic, st3_tx, st3_row = _build_stage_item("3. 替换并重启")

    def _set_stage(active_stage: int) -> None:
        stages = [(st1_ic, st1_tx), (st2_ic, st2_tx), (st3_ic, st3_tx)]
        for idx, (ic, tx) in enumerate(stages, start=1):
            if idx < active_stage:
                ic.name = ft.Icons.CHECK_CIRCLE_ROUNDED
                ic.color = ft.Colors.GREEN
                tx.color = ft.Colors.GREEN
                tx.weight = ft.FontWeight.W_500
            elif idx == active_stage:
                ic.name = ft.Icons.RADIO_BUTTON_CHECKED
                ic.color = ft.Colors.PRIMARY
                tx.color = ft.Colors.PRIMARY
                tx.weight = ft.FontWeight.W_600
            else:
                ic.name = ft.Icons.RADIO_BUTTON_UNCHECKED
                ic.color = ft.Colors.OUTLINE
                tx.color = ft.Colors.ON_SURFACE_VARIANT
                tx.weight = ft.FontWeight.NORMAL

    progress_bar = ft.ProgressBar(value=0, height=5, border_radius=3)
    progress_left_text = ft.Text("", size=11, color=ft.Colors.ON_SURFACE)
    progress_right_text = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT)

    progress_panel = ft.Container(
        visible=False,
        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
        border_radius=BORDER_RADIUS_MEDIUM,
        bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.PRIMARY),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.18, ft.Colors.PRIMARY)),
        content=ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        st1_row,
                        ft.Icon(ft.Icons.CHEVRON_RIGHT, size=13, color=ft.Colors.OUTLINE),
                        st2_row,
                        ft.Icon(ft.Icons.CHEVRON_RIGHT, size=13, color=ft.Colors.OUTLINE),
                        st3_row,
                    ],
                    spacing=6,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                progress_bar,
                ft.Row(
                    controls=[progress_left_text, progress_right_text],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=5,
            tight=True,
        ),
    )

    error_text = ft.Text("", size=12, color=ft.Colors.ERROR, selectable=True, max_lines=3)
    error_banner = ft.Container(
        visible=False,
        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
        border_radius=BORDER_RADIUS_MEDIUM,
        bgcolor=ft.Colors.with_opacity(0.08, ft.Colors.ERROR),
        content=ft.Row(
            controls=[
                ft.Icon(ft.Icons.ERROR_OUTLINE_ROUNDED, size=15, color=ft.Colors.ERROR),
                ft.Container(content=error_text, expand=True),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    # 状态控制
    dialog_alive = [True]
    active_cancel_event: list[Optional[threading.Event]] = [None]
    is_busy = [False]

    def _safe_update() -> None:
        if not dialog_alive[0]:
            return
        try:
            page.update()
        except Exception:
            pass

    # 手动下载渠道菜单（无需关闭主弹窗再套娃第二个弹窗）
    china_ver_url = f"{DOWNLOAD_URL_CHINA}/{ver_tag}"
    github_tag_url = f"{DOWNLOAD_URL_GITHUB}/tag/{ver_tag}"

    def _copy_direct_link(_):
        target_link = full_download_url or raw_full_download_url or download_url or raw_download_url or china_ver_url
        try:
            page.run_task(ft.Clipboard().set, target_link)
        except Exception:
            pass

    manual_menu = ft.PopupMenuButton(
        tooltip="选择浏览器下载渠道",
        content=ft.Container(
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            border_radius=16,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.OPEN_IN_NEW_ROUNDED, size=14, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text("手动下载", size=12, weight=ft.FontWeight.W_500),
                    ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=16, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ),
        items=[
            ft.PopupMenuItem(
                icon=ft.Icons.ROCKET_LAUNCH_OUTLINED,
                content="国内镜像下载（推荐）",
                on_click=lambda _: webbrowser.open(china_ver_url),
            ),
            ft.PopupMenuItem(
                icon=ft.Icons.PUBLIC,
                content="GitHub Release 页面",
                on_click=lambda _: webbrowser.open(github_tag_url),
            ),
            ft.PopupMenuItem(
                icon=ft.Icons.CONTENT_COPY_ROUNDED,
                content="复制安装包直链",
                on_click=_copy_direct_link,
            ),
        ],
    )

    auto_update_btn = ft.FilledButton(
        content="立即更新" if download_url else "前往下载",
        icon=ft.Icons.UPGRADE_ROUNDED if download_url else ft.Icons.OPEN_IN_BROWSER,
    )
    cancel_dl_btn = ft.OutlinedButton(
        content="取消下载",
        icon=ft.Icons.CLOSE_ROUNDED,
        visible=False,
    )
    skip_btn = ft.TextButton(
        content="跳过此版",
        visible=bool(allow_skip and config_service is not None),
    )
    close_btn = ft.TextButton(
        content="稍后" if allow_skip else "关闭",
    )

    def _set_idle_controls(button_label: str = "立即更新") -> None:
        is_busy[0] = False
        active_cancel_event[0] = None
        auto_update_btn.visible = True
        auto_update_btn.disabled = False
        auto_update_btn.content = button_label if download_url else "前往下载"
        cancel_dl_btn.visible = False
        cancel_dl_btn.disabled = False
        cancel_dl_btn.content = "取消下载"
        manual_menu.visible = True
        skip_btn.visible = bool(allow_skip and config_service is not None)
        skip_btn.disabled = False
        close_btn.visible = True
        close_btn.disabled = False

    def _close_dialog(_=None) -> None:
        if is_busy[0]:
            return
        dialog_alive[0] = False
        page._mtools_update_dialog_open = False
        try:
            page.pop_dialog()
        except Exception:
            pass

    def _on_dismiss(_=None) -> None:
        dialog_alive[0] = False
        page._mtools_update_dialog_open = False

    def _on_skip(_=None) -> None:
        if is_busy[0]:
            return
        raw_latest = getattr(update_info, "latest_version", None)
        if config_service is not None and raw_latest:
            config_service.set_config_value("skipped_version", raw_latest)
        _close_dialog()

    def _on_cancel_download(_=None) -> None:
        ev = active_cancel_event[0]
        if ev is not None and not ev.is_set():
            ev.set()
            cancel_dl_btn.disabled = True
            cancel_dl_btn.content = "取消中…"
            progress_left_text.value = "正在取消并清理临时文件…"
            progress_right_text.value = ""
            _safe_update()

    def _on_start_update(_=None) -> None:
        if is_busy[0]:
            return
        if not download_url:
            webbrowser.open(release_url or china_ver_url)
            _close_dialog()
            return

        updater = AutoUpdater()
        if updater.needs_admin_for_update():
            _show_admin_required_dialog(page)
            return

        # 用户主动开始更新时清除可能残留的跳过标记
        if config_service is not None:
            skipped = config_service.get_config_value("skipped_version", "")
            if skipped == getattr(update_info, "latest_version", None):
                config_service.set_config_value("skipped_version", "")

        cancel_ev = threading.Event()
        active_cancel_event[0] = cancel_ev
        is_busy[0] = True

        error_banner.visible = False
        progress_panel.visible = True
        _set_stage(1)
        progress_bar.value = 0
        progress_left_text.value = "正在连接更新源…"
        progress_right_text.value = ""

        auto_update_btn.visible = False
        cancel_dl_btn.visible = True
        cancel_dl_btn.disabled = False
        cancel_dl_btn.content = "取消下载"
        manual_menu.visible = False
        skip_btn.visible = False
        close_btn.visible = False
        _safe_update()

        async def _run_update_pipeline() -> None:
            active_expected_size = [known_size]
            active_mode_incremental = [is_incremental]
            start_ts = time.monotonic()
            last_ui_ts = 0.0
            last_speed_ts = start_ts
            last_speed_bytes = 0
            ema_speed = 0.0

            def _reset_telemetry(new_expected_size: int) -> None:
                nonlocal start_ts, last_ui_ts, last_speed_ts, last_speed_bytes, ema_speed
                active_expected_size[0] = new_expected_size
                start_ts = time.monotonic()
                last_ui_ts = 0.0
                last_speed_ts = start_ts
                last_speed_bytes = 0
                ema_speed = 0.0

            def _on_progress(downloaded: int, total: int) -> None:
                nonlocal last_ui_ts, last_speed_ts, last_speed_bytes, ema_speed
                now = time.monotonic()
                cur_known = active_expected_size[0]
                eff_total = total if total > 0 else cur_known
                is_done = eff_total > 0 and downloaded >= eff_total
                # 节流至 ~8 FPS，杜绝高频块回调刷爆 Flet 事件队列导致界面卡死
                if not is_done and (now - last_ui_ts) < 0.12:
                    return
                last_ui_ts = now

                dt = now - last_speed_ts
                if dt >= 0.25:
                    inst_speed = max(0.0, (downloaded - last_speed_bytes) / dt)
                    ema_speed = inst_speed if ema_speed <= 0 else (0.35 * inst_speed + 0.65 * ema_speed)
                    last_speed_ts = now
                    last_speed_bytes = downloaded

                if eff_total > 0 and cur_known <= 0:
                    prefix = "⚡ 增量包" if active_mode_incremental[0] else "包大小"
                    size_pill_holder.content = status_pill(
                        f"{prefix} {format_package_size(eff_total)}", tone="ok"
                    )

                if eff_total > 0:
                    ratio = min(1.0, downloaded / eff_total)
                    left_str = (
                        f"{format_package_size(downloaded)} / "
                        f"{format_package_size(eff_total)} ({ratio * 100:.0f}%)"
                    )
                    eta_str = (
                        format_eta_seconds((eff_total - downloaded) / ema_speed)
                        if ema_speed > 1024 and downloaded < eff_total
                        else ""
                    )
                else:
                    ratio = None
                    left_str = f"已下载 {format_package_size(downloaded)}"
                    eta_str = ""

                spd_str = format_transfer_speed(ema_speed)
                right_parts = [p for p in (spd_str, eta_str) if p]
                right_str = " · ".join(right_parts)

                progress_bar.value = ratio
                progress_left_text.value = left_str
                progress_right_text.value = right_str
                _safe_update()

            async def _download_and_extract(
                primary_url: str,
                raw_backup: Optional[str],
                exp_size: int,
                exp_sha256: Optional[str],
            ):
                fb_urls: list[str] = []
                if raw_backup and raw_backup != primary_url:
                    fb_urls.append(raw_backup)
                dl_path = await updater.download_update(
                    primary_url,
                    _on_progress,
                    cancel_event=cancel_ev,
                    expected_size=exp_size,
                    expected_sha256=exp_sha256,
                    fallback_urls=fb_urls,
                )
                _set_stage(2)
                progress_bar.value = None
                progress_left_text.value = "下载完成，正在校验并解压更新包…"
                progress_right_text.value = ""
                _safe_update()
                return await asyncio.to_thread(updater.extract_update, dl_path)

            try:
                try:
                    extract_dir = await _download_and_extract(
                        download_url,
                        raw_download_url,
                        known_size,
                        patch_sha256 if is_incremental else None,
                    )
                except UpdateCancelledError:
                    raise
                except Exception as patch_exc:
                    # 增量包若因镜像缺失、网络截断或基座校验不通过失败，自动无缝回退完整安装包
                    if is_incremental and full_download_url and full_download_url != download_url:
                        logger.warning(f"增量更新包不可用 ({patch_exc})，自动回退下载完整编译包")
                        active_mode_incremental[0] = False
                        saved_pill_holder.visible = False
                        if full_asset_size > 0:
                            size_pill_holder.content = status_pill(
                                f"包大小 {format_package_size(full_asset_size)}", tone="ok"
                            )
                        _reset_telemetry(full_asset_size)
                        _set_stage(1)
                        progress_bar.value = 0
                        progress_left_text.value = "增量包校验异常，已自动切换为完整包下载…"
                        progress_right_text.value = ""
                        _safe_update()
                        extract_dir = await _download_and_extract(
                            full_download_url,
                            raw_full_download_url,
                            full_asset_size,
                            None,
                        )
                    else:
                        raise

                # 解压校验均通过后锁定取消按钮，准备退出并拉起更新脚本
                active_cancel_event[0] = None
                cancel_dl_btn.disabled = True
                cancel_dl_btn.content = "即将重启…"
                _set_stage(3)
                progress_bar.value = 1.0
                progress_left_text.value = "更新就绪，正在退出并自动唤醒新版本…"
                progress_right_text.value = ""
                _safe_update()

                await asyncio.sleep(0.6)

                await asyncio.to_thread(
                    updater.apply_update,
                    extract_dir,
                    lambda: _trigger_graceful_update_exit(page),
                )

            except UpdateCancelledError:
                logger.info("用户取消了软件自动更新下载")
                progress_panel.visible = False
                error_banner.visible = False
                _set_idle_controls("立即更新")
                _safe_update()

            except Exception as ex:
                logger.error(f"自动更新失败: {ex}")
                progress_panel.visible = False
                error_text.value = f"{str(ex)}（可点击重试，或使用「手动下载」从国内镜像获取）"
                error_banner.visible = True
                _set_idle_controls("重试更新")
                _safe_update()

        page.run_task(_run_update_pipeline)

    auto_update_btn.on_click = _on_start_update
    cancel_dl_btn.on_click = _on_cancel_download
    skip_btn.on_click = _on_skip
    close_btn.on_click = _close_dialog

    title_controls: list[ft.Control] = [
        ft.Row(
            controls=[
                ft.Icon(ft.Icons.SYSTEM_UPDATE_ALT_ROUNDED, size=19, color=ft.Colors.PRIMARY),
                ft.Text(f"发现新版本 v{latest_ver}", size=16, weight=ft.FontWeight.W_600),
            ],
            spacing=8,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    ]
    if published_at:
        title_controls.append(
            ft.Text(f"发布于 {published_at}", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        )

    dialog = ft.AlertDialog(
        modal=True,
        title_padding=ft.Padding.only(left=20, right=20, top=16, bottom=6),
        content_padding=ft.Padding.symmetric(horizontal=20, vertical=6),
        actions_padding=ft.Padding.only(left=16, right=16, top=6, bottom=14),
        shape=ft.RoundedRectangleBorder(radius=12),
        on_dismiss=_on_dismiss,
        title=ft.Row(
            controls=title_controls,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        content=ft.Container(
            width=dialog_w,
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=meta_pills,
                        spacing=6,
                        run_spacing=4,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        width=dialog_w,
                        height=notes_h,
                        bgcolor=ft.Colors.with_opacity(0.035, ft.Colors.ON_SURFACE),
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=BORDER_RADIUS_MEDIUM,
                        content=ft.ListView(
                            controls=[
                                ft.Markdown(
                                    value=release_notes,
                                    selectable=True,
                                    extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                                    on_tap_link=lambda e: webbrowser.open(e.data),
                                )
                            ],
                            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                            spacing=4,
                        ),
                    ),
                    progress_panel,
                    error_banner,
                ],
                spacing=8,
                tight=True,
            ),
        ),
        actions=[
            manual_menu,
            skip_btn,
            close_btn,
            cancel_dl_btn,
            auto_update_btn,
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )

    page._mtools_update_dialog_open = True
    page.show_dialog(dialog)

    # 若调用方传入的 UpdateInfo 未携带 asset_size，异步轻量 HEAD 探测真实体积并刷新胶囊
    if known_size <= 0 and download_url:
        async def _probe_package_size() -> None:
            nonlocal known_size
            try:
                async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
                    resp = await client.head(download_url)
                    cl = int(resp.headers.get("content-length") or 0)
                    if cl > 0 and dialog_alive[0]:
                        known_size = cl
                        try:
                            update_info.asset_size = cl
                        except Exception:
                            pass
                        size_pill_holder.content = status_pill(
                            f"包大小 {format_package_size(cl)}", tone="ok"
                        )
                        _safe_update()
            except Exception:
                if dialog_alive[0] and known_size <= 0:
                    size_pill_holder.visible = False
                    _safe_update()

        try:
            page.run_task(_probe_package_size)
        except Exception:
            pass

    return dialog
