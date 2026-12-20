# -*- coding: utf-8 -*-
"""跨工具一键流转（Tool Handoff）辅助模块。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

import flet as ft


# 常见跨工具高价值流转链路：source_tool_id -> [(target_tool_id, label), ...]
RECOMMENDED_HANDOFFS: dict[str, list[tuple[str, str]]] = {
    # 图片链路
    "image.doc_scan": [("image.ocr", "OCR 识字"), ("others.pdf_tool", "转 PDF"), ("image.compress", "压缩")],
    "image.ocr": [("others.translate", "文本翻译"), ("others.notepad", "存入记事本"), ("others.pii_redact", "信息脱敏")],
    "image.watermark_remove": [("image.screenshot_beautify", "截图美化"), ("image.compress", "图片压缩"), ("others.screen_pin", "屏幕贴图")],
    "image.background": [("others.id_photo", "AI 证件照"), ("image.puzzle.merge", "多图拼接"), ("image.compress", "压缩")],
    "image.screenshot_beautify": [("image.compress", "图片压缩"), ("others.screen_pin", "屏幕贴图"), ("others.image_to_url", "图床上传")],
    "image.scroll_stitch": [("image.ocr", "OCR 识字"), ("image.compress", "图片压缩"), ("others.screen_pin", "贴图查看"), ("others.translate", "翻译")],
    "image.crop": [("image.screenshot_beautify", "截图美化"), ("image.ocr", "OCR 识字"), ("image.compress", "压缩")],
    "image.compress": [("others.image_to_url", "图片转 URL"), ("others.file_to_url", "分享文件"), ("others.archive_tool", "打包")],
    # 音视频链路
    "video.screen_record": [("video.silence_remove", "静音切除"), ("audio.to_text", "转字幕文字"), ("video.compress", "视频压缩")],
    "video.silence_remove": [("audio.to_text", "语音转文字"), ("video.subtitle", "配字幕"), ("video.compress", "压缩")],
    "audio.to_text": [("video.subtitle", "视频配字幕"), ("others.translate", "翻译"), ("others.notepad", "存入记事本")],
    "audio.live_transcribe": [("others.notepad", "存入记事本"), ("others.reminder", "创建提醒"), ("others.translate", "翻译")],
    "video.subtitle": [("video.compress", "视频压缩"), ("video.to_gif", "转动图"), ("video.contact_sheet", "预览墙")],
    "video.trim_merge": [("video.subtitle", "配字幕"), ("video.compress", "压缩"), ("video.to_gif", "转动图")],
    # 办公与 PDF 链路
    "others.pdf_tool": [("others.invoice_extractor", "发票汇总"), ("others.translate", "翻译文本"), ("others.file_encrypt", "加密")],
    "others.invoice_extractor": [("others.data_chart", "数据图表"), ("others.excel_tool", "Excel 工具"), ("others.notepad", "存入记事本")],
    "others.translate": [("others.notepad", "存入记事本"), ("audio.text_to_speech", "朗读合成")],
    "others.screen_pin": [("image.ocr", "OCR 识字"), ("image.screenshot_beautify", "截图美化"), ("image.compress", "压缩")],
    # 开发链路
    "dev.git_workbench": [("dev.git_changelog", "生成日志"), ("dev.text_diff", "文本对比"), ("others.notepad", "存入记事本")],
    "dev.infra_config_tool": [("dev.docker_panel", "Docker 面板"), ("dev.remote_manager", "远程连接"), ("dev.docker_convert", "命令互转")],
}


def get_recommended_handoffs(
    *,
    source_tool_id: str = "",
    file_paths: Optional[list[Path]] = None,
    has_text: bool = False,
) -> list[tuple[str, str]]:
    """根据来源工具或输出类型智能推荐下一步流转目标工具。"""
    targets: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(tid: str, label: str) -> None:
        if tid and tid != source_tool_id and tid not in seen:
            seen.add(tid)
            targets.append((tid, label))

    for tid, lbl in RECOMMENDED_HANDOFFS.get(source_tool_id, []):
        _add(tid, lbl)

    exts = {Path(p).suffix.lower() for p in (file_paths or []) if p}
    if exts & {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}:
        for tid, lbl in [
            ("image.compress", "图片压缩"),
            ("image.ocr", "OCR 识字"),
            ("image.screenshot_beautify", "截图美化"),
            ("others.screen_pin", "屏幕贴图"),
            ("others.invoice_extractor", "发票识别"),
        ]:
            _add(tid, lbl)
    if exts & {".mp4", ".mkv", ".mov", ".avi", ".webm"}:
        for tid, lbl in [
            ("video.compress", "视频压缩"),
            ("audio.to_text", "转字幕文字"),
            ("video.subtitle", "视频配字幕"),
            ("video.to_gif", "转动图"),
        ]:
            _add(tid, lbl)
    if exts & {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac"}:
        for tid, lbl in [
            ("audio.to_text", "语音转文字"),
            ("audio.compress", "音频压缩"),
            ("audio.edit", "音频剪辑"),
        ]:
            _add(tid, lbl)
    if ".pdf" in exts:
        for tid, lbl in [
            ("others.pdf_tool", "PDF 工具"),
            ("others.invoice_extractor", "发票汇总"),
            ("others.file_encrypt", "文件加密"),
        ]:
            _add(tid, lbl)
    if has_text:
        for tid, lbl in [
            ("others.notepad", "存入记事本"),
            ("others.translate", "文本翻译"),
            ("others.pii_redact", "信息脱敏"),
        ]:
            _add(tid, lbl)
    return targets[:6]


def build_result_handoff_bar(
    page: Optional[ft.Page],
    *,
    source_tool_id: str = "",
    get_text: Optional[Callable[[], str]] = None,
    get_files: Optional[Callable[[], list[Path]]] = None,
    extra_targets: Optional[list[tuple[str, str]]] = None,
    label: str = "下一步 →",
) -> ft.Container:
    """构建统一结果流转快捷条，挂在工具结果区底部即可一键串联下游工具。"""
    try:
        sample_files = get_files() if callable(get_files) else None
    except Exception:
        sample_files = None
    try:
        sample_text = get_text() if callable(get_text) else ""
    except Exception:
        sample_text = ""
    targets: list[tuple[str, str]] = list(extra_targets or [])
    seen = {tid for tid, _ in targets}
    for tid, lbl in get_recommended_handoffs(
        source_tool_id=source_tool_id,
        file_paths=sample_files,
        has_text=bool(sample_text),
    ):
        if tid not in seen:
            seen.add(tid)
            targets.append((tid, lbl))

    def _dispatch(tid: str) -> None:
        files = get_files() if callable(get_files) else None
        text = get_text() if callable(get_text) else None
        send_to_tool(page, tid, text=text or None, files=files or None)

    chips: list[ft.Control] = [
        ft.Text(label, size=11, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT)
    ]
    for tid, lbl in targets[:5]:
        chips.append(
            ft.Container(
                content=ft.Row(
                    [
                        ft.Text(lbl, size=11, color=ft.Colors.PRIMARY, weight=ft.FontWeight.W_500),
                        ft.Icon(ft.Icons.ARROW_OUTWARD_ROUNDED, size=12, color=ft.Colors.PRIMARY),
                    ],
                    spacing=3,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.symmetric(horizontal=9, vertical=4),
                border_radius=12,
                bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.PRIMARY),
                border=ft.Border.all(0.75, ft.Colors.with_opacity(0.28, ft.Colors.PRIMARY)),
                ink=True,
                on_click=lambda e, target_id=tid: _dispatch(target_id),
            )
        )
    return ft.Container(
        data="__result_handoff_bar__",
        content=ft.Row(
            controls=chips,
            wrap=True,
            spacing=6,
            run_spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        padding=ft.Padding.symmetric(horizontal=8, vertical=6),
        border_radius=10,
        bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.ON_SURFACE),
        border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
    )


def send_to_tool(
    page: Optional[ft.Page],
    tool_id: str,
    *,
    text: Optional[str] = None,
    files: Optional[list[Path]] = None,
) -> bool:
    """打开目标工具并尝试将文本或文件直接注入其输入区。"""
    if page is None:
        return False
    main_view = getattr(page, "_main_view", None)
    if main_view is not None and hasattr(main_view, "open_tool_with_payload"):
        main_view.open_tool_with_payload(tool_id, text=text, files=files)
        return True
    if main_view is not None and hasattr(main_view, "_open_tool_by_id"):
        main_view._open_tool_by_id(tool_id)
        return True
    return False


def apply_text_to_view(view: object, text: str) -> bool:
    """将跨工具流转的文本内容尽力填入目标视图的主输入框。"""
    if not text:
        return False
    if hasattr(view, "apply_handoff_text") and callable(getattr(view, "apply_handoff_text")):
        try:
            view.apply_handoff_text(text)
            return True
        except Exception:
            pass

    for attr in (
        "input_field",
        "left_input",
        "input_text",
        "url_input",
        "jwt_input",
        "base64_input",
        "secret_input",
        "log_input",
        "raw_input",
        "sql_input",
        "source_input",
        "prompt_input",
        "spec_input",
        "tabular_input",
        "clip_tf",
    ):
        ctrl = getattr(view, attr, None)
        if ctrl is None:
            continue
        if isinstance(ctrl, ft.Ref):
            ctrl = ctrl.current
        if isinstance(ctrl, ft.TextField):
            ctrl.value = text
            for runner in ("_run", "_convert", "_process", "_analyze", "_inspect", "_redact", "_parse_url", "_refresh"):
                fn = getattr(view, runner, None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass
                    break
            return True
    return False


def build_handoff_menu(
    page: Optional[ft.Page],
    get_text: Callable[[], str],
    targets: list[tuple[str, str]],
    *,
    tooltip: str = "发送到其他工具",
) -> ft.PopupMenuButton:
    """构建轻量级「发送到…」下拉菜单按钮。"""
    items = []
    for tool_id, label in targets:
        items.append(
            ft.PopupMenuItem(
                content=label,
                height=40,
                padding=ft.Padding.symmetric(horizontal=16, vertical=8),
                on_click=lambda e, tid=tool_id: send_to_tool(page, tid, text=get_text()),
            )
        )
    return ft.PopupMenuButton(
        content=ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.SEND_AND_ARCHIVE_OUTLINED, size=16),
                    ft.Text("发送到", size=13),
                    ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=16),
                ],
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=7),
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=20,
        ),
        tooltip=tooltip,
        items=items,
    )
