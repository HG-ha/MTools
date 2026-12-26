# -*- coding: utf-8 -*-
"""AI 换脸工作台视图（图片换脸 / 视频流式换脸 / 摄像头实时换脸三合一）。"""

from __future__ import annotations

import asyncio
import gc
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, List, Optional

import cv2
import flet as ft
import numpy as np

from components.surface import SurfaceContainer
from components.model_controls import ModelToolView, attach_model_management, model_action
from components.model_manager import ModelManager
from components.workspace_ui import (
    FileWorkspaceColumn,
    ResizableSplitRow,
    WorkspaceActionPill,
    pinned_action_bar,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_output_options_panel,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import (
    DEFAULT_FACE_SWAP_MODEL_KEY,
    FACE_SWAP_MODELS,
    PADDING_MEDIUM,
    PADDING_SMALL,
)
from services import ConfigService, FFmpegService, ImageService
from services.face_swap_service import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    DiscoveredTargetFace,
    FaceMappingRule,
    FaceSwapService,
    LiveCamSwapRunner,
    SourceFaceProfile,
    build_stream_target_url,
    encode_frame_jpeg_data_url,
    imread_unicode,
    probe_available_cameras,
)
from services.model_store import ACTIVE_DOWNLOAD_STATES, get_model_store
from utils import format_file_size, get_unique_path, logger
from utils.lifecycle import close_dialog
from utils.file_utils import get_directory_path, pick_files

_TRANSPARENT_1PX_PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _format_mmss(sec: float) -> str:
    sec = max(0.0, float(sec or 0.0))
    mm = int(sec // 60)
    ss = sec - mm * 60
    return f"{mm:02d}:{ss:04.1f}"


def _read_image_preview_capped(path: Path, max_side: int = 1280) -> tuple[Optional[np.ndarray], int, int, float]:
    """读取图片用于界面预览与人脸定位：超大图立即降采样至 <=max_side 并释放原尺寸缓冲，杜绝批量高清大图内存暴涨。"""
    raw = imread_unicode(path)
    if raw is None or raw.size == 0:
        return None, 0, 0, 1.0
    oh, ow = raw.shape[:2]
    longest = max(oh, ow)
    if longest > max_side:
        sc = float(max_side) / float(longest)
        nw = max(16, int(round(ow * sc)))
        nh = max(16, int(round(oh * sc)))
        small = cv2.resize(raw, (nw, nh), interpolation=cv2.INTER_AREA)
        del raw
        return small, ow, oh, sc
    return raw, ow, oh, 1.0


def _downscale_frame_in_place(frame: np.ndarray, max_side: int = 960) -> tuple[np.ndarray, float]:
    """将视频抽帧画面限制在 <=max_side（单帧封顶 ~2MB），避免 4K 视频拖动预览占用大块内存。"""
    oh, ow = frame.shape[:2]
    longest = max(oh, ow)
    if longest > max_side:
        sc = float(max_side) / float(longest)
        nw = max(16, int(round(ow * sc)))
        nh = max(16, int(round(oh * sc)))
        small = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
        return small, sc
    return frame, 1.0


@dataclass
class _BoundSourceChoice:
    """界面已提取并可一键复用的源人脸选项（仅保存轻量 88x88 头像与 512 维特征）。"""

    choice_id: str
    label: str
    path: Optional[Path]
    profile: SourceFaceProfile
    avatar_url: str


@dataclass
class _TargetSlot:
    """图片或视频中检测出的可映射目标人物槽位。"""

    slot_id: str
    label: str
    target_face: DiscoveredTargetFace
    avatar_url: str
    orig_bbox: Optional[np.ndarray] = None
    bound_source: Optional[_BoundSourceChoice] = None


@dataclass
class _ImageMappingState:
    """单张目标图片的多脸映射元数据（不驻留任何像素帧数组，百张 4K 图仅占数 KB）。"""

    orig_w: int = 0
    orig_h: int = 0
    preview_w: int = 0
    preview_h: int = 0
    preview_scale: float = 1.0
    slots: List[_TargetSlot] = field(default_factory=list)
    detected: bool = False
    showing_swapped_preview: bool = False


@dataclass
class _VideoMappingState:
    """单个目标视频的时间轴与角色映射元数据（不驻留像素帧数组，恒定 O(1) 内存）。"""

    total_frames: int = 0
    fps: float = 25.0
    duration_sec: float = 0.0
    current_frame_idx: int = 0
    preview_scale: float = 1.0
    current_frame_faces: List[DiscoveredTargetFace] = field(default_factory=list)
    current_frame_slot_indices: List[int] = field(default_factory=list)
    roster_slots: List[_TargetSlot] = field(default_factory=list)
    detected_any: bool = False
    scanned_full: bool = False
    showing_swapped_preview: bool = False


def _coerce_paths(items: Optional[Iterable[Any]]) -> List[Path]:
    """统一将 FilePickerFile / DropzoneFile / dict / str / Path 安全解包为本地 Path 列表。"""
    paths: List[Path] = []
    for item in items or []:
        if item is None:
            continue
        if isinstance(item, Path):
            paths.append(item)
        elif isinstance(item, (str, os.PathLike)):
            raw = str(item).strip()
            if raw:
                paths.append(Path(raw))
        elif isinstance(item, dict):
            raw = str(item.get("path") or "").strip()
            if raw:
                paths.append(Path(raw))
        else:
            raw = str(getattr(item, "path", "") or "").strip()
            if raw:
                paths.append(Path(raw))
    return paths


class FaceSwapView(ModelToolView):
    """三合一 AI 换脸工作台（支持单图/批量换脸、长视频音轨无损流式换脸与摄像头低延迟实时换脸）。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: Optional[ImageService] = None,
        ffmpeg_service: Optional[FFmpegService] = None,
        on_back: Optional[Callable] = None,
        initial_tab: str = "image",
    ) -> None:
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.image_service: Optional[ImageService] = image_service
        self.ffmpeg_service: FFmpegService = ffmpeg_service or FFmpegService(config_service)
        self.on_back: Optional[Callable] = on_back

        self.expand: bool = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )

        self.active_tab: str = initial_tab if initial_tab in {"image", "video", "live"} else "image"
        self.swap_service: Optional[FaceSwapService] = None
        self._loaded_model_key: Optional[str] = None

        # 源参考脸与多人锁定参考脸状态
        self.source_path: Optional[Path] = None
        self.source_face_index: int = 0
        self._cached_source_profile: Optional[SourceFaceProfile] = None
        self._cached_source_key: Optional[tuple] = None

        self.target_ref_path: Optional[Path] = None
        self._cached_target_ref_emb: Optional[np.ndarray] = None

        # 目标文件队列与多脸一对一可视化映射状态（严格 O(1) 单帧预览缓冲，防内存溢出）
        self.target_image_files: List[Path] = []
        self.target_video_files: List[Path] = []
        self.selected_files: List[Path] = []  # 兼容通用文件检测属性
        self.active_image_idx: int = 0
        self.active_video_idx: int = 0
        self._image_states: dict[str, _ImageMappingState] = {}
        self._video_states: dict[str, _VideoMappingState] = {}
        self._source_pool: List[_BoundSourceChoice] = []

        # 全局至多仅驻留 1 张当前活动预览帧（<=1280px，封顶 ~3.5MB）
        self._active_image_path_key: str = ""
        self._active_image_bgr: Optional[np.ndarray] = None
        self._active_image_swapped_url: str = ""

        self._active_video_path_key: str = ""
        self._active_video_bgr: Optional[np.ndarray] = None
        self._active_video_swapped_url: str = ""
        self._active_video_base_img: Optional[ft.Image] = None
        self._active_video_box_controls: List[ft.Control] = []

        # 常驻单句柄实时拖动抽帧线程（最新帧覆盖零积压，空闲 1.5s 自动退出线程释放资源）
        self._scrub_cap_lock = threading.Lock()
        self._scrub_cap: Optional[cv2.VideoCapture] = None
        self._scrub_cap_key: str = ""
        self._scrub_last_pos: int = -999
        self._scrub_req_lock = threading.Lock()
        self._scrub_pending_frame: Optional[int] = None
        self._scrub_wake = threading.Event()
        self._scrub_worker_alive: bool = False
        self._last_scrub_push_ts: float = 0.0
        self._ui_loop: Optional[asyncio.AbstractEventLoop] = None

        # 大图选脸弹窗引用与响应式窗口监听
        self._zoom_dialog_refresh_cb: Optional[Callable[[], None]] = None
        self._zoom_dialog_base_img: Optional[ft.Image] = None
        self._sidebar_collapsed: bool = False
        self._prev_page_on_resized: Optional[Callable] = None
        self._cam_restart_lock = threading.Lock()
        self._model_mgr_dlg: Optional[ft.AlertDialog] = None
        self._resize_hooked: bool = False
        self._last_resize_ts: float = 0.0

        # 运行与取消状态
        self._processing: bool = False
        self.should_cancel: bool = False
        self._immersive_live: bool = False
        self._last_live_push_ts: float = 0.0

        self.live_runner = LiveCamSwapRunner(
            on_frame=self._on_live_frame_from_worker,
            on_error=self._on_live_error_from_worker,
        )

        self._default_output_dir = self.config_service.get_output_dir() / "face_swap"
        self._build_ui()
        attach_model_management(self, "faceswap")
        self._sync_tab_visibility(do_update=False)
        self._refresh_model_badge(do_update=False)

    # -------------------------------------------------------------------------
    # 保活、内存回收与 ModelToolView 生命周期接口
    # -------------------------------------------------------------------------

    def did_mount(self) -> None:
        super().did_mount()
        try:
            self._ui_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        if not self._resize_hooked and self._page is not None:
            self._prev_page_on_resized = getattr(self._page, "on_resized", None)
            self._page.on_resized = self._on_window_resized
            self._resize_hooked = True

    def will_unmount(self) -> None:
        self._unhook_resize_listener()
        self._close_scrub_cap()
        super().will_unmount()

    def _unhook_resize_listener(self) -> None:
        if self._resize_hooked and self._page is not None:
            if getattr(self._page, "on_resized", None) == self._on_window_resized:
                self._page.on_resized = self._prev_page_on_resized
            self._prev_page_on_resized = None
            self._resize_hooked = False

    def _on_window_resized(self, e) -> None:
        if callable(self._prev_page_on_resized):
            try:
                self._prev_page_on_resized(e)
            except Exception:
                pass
        if self._disposed or not self._attached or self._processing:
            return
        now = time.monotonic()
        if now - self._last_resize_ts < 0.06:
            return
        self._last_resize_ts = now
        self._rerender_current_canvas_for_layout()

    def _close_scrub_cap(self) -> None:
        with self._scrub_req_lock:
            self._scrub_pending_frame = None
        with self._scrub_cap_lock:
            if self._scrub_cap is not None:
                try:
                    self._scrub_cap.release()
                except Exception:
                    pass
                self._scrub_cap = None
            self._scrub_cap_key = ""
            self._scrub_last_pos = -999

    def _drop_inactive_preview_buffers(self, *, keep_tab: str = "") -> None:
        if keep_tab != "image":
            self._active_image_bgr = None
            self._active_image_path_key = ""
            self._active_image_swapped_url = ""
        if keep_tab != "video":
            self._close_scrub_cap()
            with self._scrub_cap_lock:
                self._active_video_bgr = None
                self._active_video_path_key = ""
                self._active_video_swapped_url = ""
                self._active_video_base_img = None
                self._active_video_box_controls = []

    @property
    def is_processing(self) -> bool:
        return bool(self._processing or self.live_runner.is_running)

    def _has_bound_mappings_for_tab(self, tab: str) -> bool:
        if tab == "video":
            for vp in self.target_video_files:
                vst = self._video_states.get(str(vp.resolve()))
                if vst and any(s.bound_source is not None for s in vst.roster_slots):
                    return True
            return False
        for ip in self.target_image_files:
            ist = self._image_states.get(str(ip.resolve()))
            if ist and any(s.bound_source is not None for s in ist.slots):
                return True
        return False

    def has_input(self) -> bool:
        if self.active_tab == "live":
            return True
        if self.active_tab == "video":
            return bool(self.target_video_files) and (
                self.source_path is not None or self._has_bound_mappings_for_tab("video")
            )
        return bool(self.target_image_files) and (
            self.source_path is not None or self._has_bound_mappings_for_tab("image")
        )

    def _release_sessions(self) -> None:
        if self.live_runner.is_running:
            return
        self._close_scrub_cap()
        if self.swap_service is not None:
            try:
                self.swap_service.unload()
            except Exception as exc:
                logger.warning("释放换脸模型会话异常: %s", exc)
            self.swap_service = None
            self._loaded_model_key = None
        gc.collect()

    def _request_active_cancel(self) -> None:
        self.should_cancel = True
        self._close_scrub_cap()
        if self.live_runner.is_running:
            self.live_runner.stop()

    def _dispose_tool(self) -> None:
        self._unhook_resize_listener()
        if self.live_runner.is_running:
            self.live_runner.stop()
        if self._immersive_live:
            self._set_immersive_mode(False)
        self._drop_inactive_preview_buffers(keep_tab="")
        self._image_states.clear()
        self._video_states.clear()
        self._source_pool.clear()
        self._zoom_dialog_refresh_cb = None
        self._zoom_dialog_base_img = None
        self._release_sessions()

    # -------------------------------------------------------------------------
    # UI 构建（紧凑单行工具栏 + 右侧源脸收纳 + 响应式防裁切画布 + 一体式时间轴）
    # -------------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.mode_tabs, self._set_mode_tab = segmented_tabs(
            [
                ("image", "图片换脸", ft.Icons.PHOTO_CAMERA_FRONT_ROUNDED),
                ("video", "视频换脸", ft.Icons.VIDEO_CAMERA_FRONT_ROUNDED),
                ("live", "摄像头实时", ft.Icons.VIDEOCAM_ROUNDED),
            ],
            self.active_tab,
            self._on_tab_changed,
        )
        self.model_mgr_btn = WorkspaceActionPill(
            "模型管理",
            ft.Icons.DOWNLOAD_FOR_OFFLINE_ROUNDED,
            self._on_open_model_manager,
            tooltip="管理与预下载 AI 换脸 ONNX 模型",
        )
        self.toggle_sidebar_btn = WorkspaceActionPill(
            "收起参数",
            ft.Icons.VIEW_SIDEBAR_OUTLINED,
            self._on_toggle_right_sidebar,
            tooltip="收起或展开右侧参数栏，在小尺寸窗口下获得更大的预览与选脸画面",
        )
        self.header_bar = tool_header(
            "AI 换脸",
            "纯本地 ONNX 隐私换脸 · 支持画面点选多人一对一换脸、视频流式合成与实时摄像头",
            self._on_back_click,
            actions=[self.mode_tabs, self.model_mgr_btn, self.toggle_sidebar_btn],
        )

        # ---- 默认源人脸紧凑卡片（收纳进右侧可滚动参数面板顶部，左侧 100% 空间留给画面！） ----
        self.source_avatar_img = ft.Image(
            src=_TRANSPARENT_1PX_PNG,
            width=40,
            height=40,
            fit=ft.BoxFit.COVER,
            border_radius=ft.BorderRadius.all(7),
            visible=False,
            gapless_playback=True,
        )
        self.source_avatar_placeholder = ft.Container(
            width=40,
            height=40,
            border_radius=7,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(ft.Icons.FACE_RETOUCHING_NATURAL_ROUNDED, size=20, color=ft.Colors.PRIMARY),
        )
        self.source_title_text = ft.Text(
            "未选默认源脸（可直接在画面点选）",
            size=12,
            weight=ft.FontWeight.W_600,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.source_sub_text = ft.Text(
            "单人快换选此项；多人可在左图点选分别绑定",
            size=10.5,
            color=ft.Colors.ON_SURFACE_VARIANT,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.source_idx_dropdown = workspace_dropdown(
            label="源图含多张脸，请选择取哪张",
            value="0",
            expand=True,
            dense=True,
            options=[
                ft.dropdown.Option("0", "主脸 / 左起 #1"),
                ft.dropdown.Option("1", "左起第 2 张脸 (#2)"),
                ft.dropdown.Option("2", "左起第 3 张脸 (#3)"),
            ],
            on_select=self._on_source_face_idx_change,
        )
        self.source_idx_row = ft.Row([self.source_idx_dropdown], visible=False)
        self.clear_source_btn = ft.IconButton(
            icon=ft.Icons.CLOSE_ROUNDED,
            icon_size=15,
            width=26,
            height=26,
            padding=0,
            tooltip="清除默认源脸",
            visible=False,
            on_click=self._on_clear_source,
        )
        self.source_card = SurfaceContainer(
            surface_role="card",
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=9,
            padding=ft.Padding.symmetric(horizontal=9, vertical=7),
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Stack([self.source_avatar_placeholder, self.source_avatar_img], width=40, height=40),
                            ft.Column(
                                [self.source_title_text, self.source_sub_text],
                                spacing=1,
                                expand=True,
                                tight=True,
                            ),
                            ft.FilledTonalButton(
                                "选择源脸",
                                icon=ft.Icons.PERSON_ADD_ALT_1_ROUNDED,
                                on_click=self._on_pick_source_face,
                            ),
                            self.clear_source_btn,
                        ],
                        spacing=7,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.source_idx_row,
                ],
                spacing=6,
                tight=True,
            ),
        )

        # ---- Tab 1: 图片换脸主舞台（单行工具栏 + 自适应无遮挡画布 + 单行紧凑映射条） ----
        self.image_file_list = FileWorkspaceColumn(
            on_empty_click=self._on_pick_target_images,
            empty_title="选择要被替换的目标图片（支持单张或批量 · 直接在画面点选要换的人脸）",
            empty_hint="支持 JPG / PNG / WebP / BMP / GIF 动图，多人合照可将不同人物分别换成不同的脸",
            empty_icon=ft.Icons.ADD_PHOTO_ALTERNATE_ROUNDED,
            spacing=6,
        )
        self.image_count_text = ft.Text("未选择目标图片", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True)
        self.single_image_name_text = ft.Text("", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT, width=140, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS)
        self.active_image_dropdown = workspace_dropdown(
            value="0",
            width=168,
            dense=True,
            options=[],
            on_select=self._on_active_image_select,
        )
        self.image_nav_row = ft.Row(
            controls=[
                ft.IconButton(
                    icon=ft.Icons.CHEVRON_LEFT_ROUNDED,
                    icon_size=17,
                    width=26,
                    height=26,
                    padding=0,
                    tooltip="上一张图片",
                    on_click=lambda _: self._step_active_image(-1),
                ),
                self.active_image_dropdown,
                ft.IconButton(
                    icon=ft.Icons.CHEVRON_RIGHT_ROUNDED,
                    icon_size=17,
                    width=26,
                    height=26,
                    padding=0,
                    tooltip="下一张图片",
                    on_click=lambda _: self._step_active_image(1),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                    icon_size=16,
                    width=26,
                    height=26,
                    padding=0,
                    tooltip="从队列移除当前图片",
                    on_click=lambda _: self._remove_target_image(self.active_image_idx),
                ),
            ],
            spacing=2,
            tight=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.image_detect_btn = ft.TextButton(
            "识别人脸",
            icon=ft.Icons.PERSON_SEARCH_ROUNDED,
            on_click=self._on_preview_face_numbers,
            tooltip="识别当前图片中的全部人脸并生成可点击选框",
        )
        self.image_preview_swap_btn = ft.FilledTonalButton(
            "预览换脸",
            icon=ft.Icons.AUTO_FIX_HIGH_ROUNDED,
            on_click=self._on_toggle_image_swap_preview,
            tooltip="在当前画面即时预览换脸合成效果",
        )
        self.image_clear_btn = ft.TextButton(
            "清空",
            icon=ft.Icons.CLEAR_ALL_ROUNDED,
            visible=False,
            on_click=self._on_clear_target_images,
        )
        self.image_canvas_actions_row = ft.Row(
            controls=[self.image_detect_btn, self.image_preview_swap_btn, self.image_clear_btn],
            spacing=4,
            tight=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 兼容属性与极简右上角角标（绝不遮挡画面内容）
        self.image_preview_img = ft.Image(
            src=_TRANSPARENT_1PX_PNG,
            fit=ft.BoxFit.CONTAIN,
            gapless_playback=True,
            visible=False,
        )
        self.image_preview_caption = ft.Text("0 人", size=11, color="#E6EDF3", no_wrap=True)
        self.image_corner_bar = ft.Container(
            bgcolor="#BF131822",
            border=ft.Border.all(1, "#33FFFFFF"),
            border_radius=999,
            padding=ft.Padding.only(left=9, right=4, top=2, bottom=2),
            content=ft.Row(
                controls=[
                    self.image_preview_caption,
                    ft.IconButton(
                        icon=ft.Icons.OPEN_IN_FULL_ROUNDED,
                        icon_size=14,
                        icon_color="#E6EDF3",
                        width=24,
                        height=24,
                        padding=0,
                        tooltip="弹出大图精细点选人脸映射",
                        on_click=lambda _: self._open_zoom_mapping_dialog("image"),
                    ),
                ],
                spacing=3,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        self.image_canvas_holder = ft.Container(alignment=ft.Alignment.CENTER, expand=True)
        self.image_mapping_cards_row = ft.Row(
            controls=[],
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.image_sync_batch_btn = ft.IconButton(
            icon=ft.Icons.COPY_ALL_ROUNDED,
            icon_size=16,
            width=28,
            height=28,
            padding=0,
            visible=False,
            tooltip="同步当前人物映射关系到队列全部图片",
            on_click=self._on_sync_image_mappings_to_all,
        )
        self.image_clear_map_btn = ft.IconButton(
            icon=ft.Icons.RESTART_ALT_ROUNDED,
            icon_size=16,
            width=28,
            height=28,
            padding=0,
            visible=False,
            tooltip="清空当前图片的人物绑定",
            on_click=lambda _: self._clear_current_file_mappings("image"),
        )
        self.image_empty_box = ft.Container(
            content=self.image_file_list,
            expand=True,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=PADDING_SMALL,
        )
        self.image_workspace_box = ft.Column(
            controls=[
                SurfaceContainer(
                    surface_role="panel",
                    expand=True,
                    bgcolor="#0E1117",
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                    padding=6,
                    clip_behavior=ft.ClipBehavior.HARD_EDGE,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Stack(
                        controls=[
                            self.image_canvas_holder,
                            ft.Container(content=self.image_corner_bar, top=4, right=6),
                        ],
                        expand=True,
                    ),
                ),
                SurfaceContainer(
                    surface_role="card",
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=9,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.SUPERVISED_USER_CIRCLE_ROUNDED, size=15, color=ft.Colors.PRIMARY),
                            ft.Text("人脸映射", size=11.5, weight=ft.FontWeight.W_600, no_wrap=True),
                            ft.Container(content=self.image_mapping_cards_row, expand=True),
                            self.image_sync_batch_btn,
                            self.image_clear_map_btn,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),
            ],
            expand=True,
            spacing=6,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.image_preview_box = self.image_workspace_box

        self.image_stage = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择图片", icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED, on_click=self._on_pick_target_images),
                        ft.Button("文件夹", icon=ft.Icons.CREATE_NEW_FOLDER_OUTLINED, on_click=self._on_pick_target_image_dir),
                        self.single_image_name_text,
                        self.image_nav_row,
                        self.image_canvas_actions_row,
                    ],
                    spacing=6,
                    run_spacing=4,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.image_empty_box,
                self.image_workspace_box,
            ],
            expand=True,
            spacing=6,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        # ---- Tab 2: 视频换脸主舞台（单行工具栏 + 一体式实时拖动播放器 + 单行角色映射条） ----
        self.video_file_list = FileWorkspaceColumn(
            on_empty_click=self._on_pick_target_videos,
            empty_title="选择要换脸的目标视频（进度条实时丝滑拖动选脸 · 自动保留原音轨）",
            empty_hint="支持拖动进度条点选任意时刻入镜的人物，或一键扫描全片角色分别绑定源脸",
            empty_icon=ft.Icons.VIDEO_FILE_ROUNDED,
            spacing=6,
        )
        self.video_count_text = ft.Text("未选择目标视频", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True)
        self.single_video_name_text = ft.Text("", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT, width=135, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS)
        self.active_video_dropdown = workspace_dropdown(
            value="0",
            width=168,
            dense=True,
            options=[],
            on_select=self._on_active_video_select,
        )
        self.video_nav_row = ft.Row(
            controls=[
                ft.IconButton(
                    icon=ft.Icons.CHEVRON_LEFT_ROUNDED,
                    icon_size=17,
                    width=26,
                    height=26,
                    padding=0,
                    tooltip="上一个视频",
                    on_click=lambda _: self._step_active_video(-1),
                ),
                self.active_video_dropdown,
                ft.IconButton(
                    icon=ft.Icons.CHEVRON_RIGHT_ROUNDED,
                    icon_size=17,
                    width=26,
                    height=26,
                    padding=0,
                    tooltip="下一个视频",
                    on_click=lambda _: self._step_active_video(1),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                    icon_size=16,
                    width=26,
                    height=26,
                    padding=0,
                    tooltip="从队列移除当前视频",
                    on_click=lambda _: self._remove_target_video(self.active_video_idx),
                ),
            ],
            spacing=2,
            tight=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.video_scan_roles_btn = ft.TextButton(
            "扫描全片人物",
            icon=ft.Icons.TRAVEL_EXPLORE_ROUNDED,
            on_click=self._on_scan_video_all_roles,
            tooltip="跨时间轴均匀抽样扫描整段视频，自动按面部特征去重找出中途入镜的全部角色",
        )
        self.video_preview_swap_btn = ft.FilledTonalButton(
            "预览当前帧",
            icon=ft.Icons.AUTO_FIX_HIGH_ROUNDED,
            on_click=self._on_toggle_video_swap_preview,
            tooltip="在当前时间轴画面上即时预览多角色换脸效果",
        )
        self.video_clear_btn = ft.TextButton(
            "清空",
            icon=ft.Icons.CLEAR_ALL_ROUNDED,
            visible=False,
            on_click=self._on_clear_target_videos,
        )
        self.video_canvas_actions_row = ft.Row(
            controls=[self.video_scan_roles_btn, self.video_preview_swap_btn, self.video_clear_btn],
            spacing=4,
            tight=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.video_live_preview_img = ft.Image(
            src=_TRANSPARENT_1PX_PNG,
            fit=ft.BoxFit.CONTAIN,
            expand=True,
            gapless_playback=True,
            visible=False,
        )
        self.video_preview_label = ft.Text("0 人", size=11, color="#E6EDF3", no_wrap=True)
        self.video_corner_bar = ft.Container(
            bgcolor="#BF131822",
            border=ft.Border.all(1, "#33FFFFFF"),
            border_radius=999,
            padding=ft.Padding.only(left=9, right=4, top=2, bottom=2),
            content=ft.Row(
                controls=[
                    self.video_preview_label,
                    ft.IconButton(
                        icon=ft.Icons.OPEN_IN_FULL_ROUNDED,
                        icon_size=14,
                        icon_color="#E6EDF3",
                        width=24,
                        height=24,
                        padding=0,
                        tooltip="弹出大图精细拖动时间轴与点选人物映射",
                        on_click=lambda _: self._open_zoom_mapping_dialog("video"),
                    ),
                ],
                spacing=3,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        self.video_canvas_holder = ft.Container(alignment=ft.Alignment.CENTER, expand=True)
        self.video_time_text = ft.Text("00:00.0 / 00:00.0", size=11, color="#C9D1D9", no_wrap=True)
        self.video_timeline_slider = ft.Slider(
            min=0,
            max=100,
            value=0,
            expand=True,
            on_change=self._on_video_slider_dragging,
            on_change_end=self._on_video_slider_seek,
        )
        self.video_mapping_cards_row = ft.Row(
            controls=[],
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.video_sync_batch_btn = ft.IconButton(
            icon=ft.Icons.COPY_ALL_ROUNDED,
            icon_size=16,
            width=28,
            height=28,
            padding=0,
            visible=False,
            tooltip="将当前视频绑定的角色关系同步到队列全部视频",
            on_click=self._on_sync_video_mappings_to_all,
        )
        self.video_clear_map_btn = ft.IconButton(
            icon=ft.Icons.RESTART_ALT_ROUNDED,
            icon_size=16,
            width=28,
            height=28,
            padding=0,
            visible=False,
            tooltip="清空当前视频的角色绑定",
            on_click=lambda _: self._clear_current_file_mappings("video"),
        )
        self.video_empty_box = ft.Container(
            content=self.video_file_list,
            expand=True,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=PADDING_SMALL,
        )
        self.video_workspace_box = ft.Column(
            controls=[
                # 一体化播放器容器（上方自适应画面 + 底边内嵌实时进度条，零多余间距）
                SurfaceContainer(
                    surface_role="panel",
                    expand=True,
                    bgcolor="#0E1117",
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                    padding=ft.Padding.only(left=6, right=6, top=6, bottom=2),
                    clip_behavior=ft.ClipBehavior.HARD_EDGE,
                    content=ft.Column(
                        controls=[
                            ft.Stack(
                                controls=[
                                    self.video_canvas_holder,
                                    ft.Container(content=self.video_live_preview_img, alignment=ft.Alignment.CENTER, expand=True),
                                    ft.Container(content=self.video_corner_bar, top=4, right=4),
                                ],
                                expand=True,
                            ),
                            ft.Row(
                                controls=[
                                    ft.Icon(ft.Icons.SCHEDULE_ROUNDED, size=13.5, color="#58A6FF"),
                                    self.video_time_text,
                                    ft.IconButton(
                                        icon=ft.Icons.CHEVRON_LEFT_ROUNDED,
                                        icon_size=16,
                                        icon_color="#C9D1D9",
                                        width=24,
                                        height=24,
                                        padding=0,
                                        tooltip="后退 1 秒",
                                        on_click=lambda _: self._step_video_time(-1.0),
                                    ),
                                    self.video_timeline_slider,
                                    ft.IconButton(
                                        icon=ft.Icons.CHEVRON_RIGHT_ROUNDED,
                                        icon_size=16,
                                        icon_color="#C9D1D9",
                                        width=24,
                                        height=24,
                                        padding=0,
                                        tooltip="前进 1 秒",
                                        on_click=lambda _: self._step_video_time(1.0),
                                    ),
                                ],
                                spacing=4,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        spacing=0,
                        expand=True,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                ),
                SurfaceContainer(
                    surface_role="card",
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=9,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.RECENT_ACTORS_ROUNDED, size=15, color=ft.Colors.PRIMARY),
                            ft.Text("角色映射", size=11.5, weight=ft.FontWeight.W_600, no_wrap=True),
                            ft.Container(content=self.video_mapping_cards_row, expand=True),
                            self.video_sync_batch_btn,
                            self.video_clear_map_btn,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),
            ],
            expand=True,
            spacing=6,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.video_preview_box = self.video_workspace_box

        self.video_stage = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择视频", icon=ft.Icons.VIDEO_LIBRARY_OUTLINED, on_click=self._on_pick_target_videos),
                        self.single_video_name_text,
                        self.video_nav_row,
                        self.video_canvas_actions_row,
                    ],
                    spacing=6,
                    run_spacing=4,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.video_empty_box,
                self.video_workspace_box,
            ],
            expand=True,
            spacing=6,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        # ---- Tab 3: 摄像头实时换脸主舞台 ----
        self.camera_dropdown = workspace_dropdown(
            label="采集设备",
            value="0",
            expand=True,
            dense=True,
            options=[ft.dropdown.Option("0", "默认摄像头 #0")],
            on_select=self._on_live_device_or_res_change,
        )
        self.cam_res_dropdown = workspace_dropdown(
            label="分辨率",
            value="1280x720",
            width=182,
            dense=True,
            options=[
                ft.dropdown.Option("640x480", "640×480 极速"),
                ft.dropdown.Option("1280x720", "1280×720 高清"),
                ft.dropdown.Option("1920x1080", "1920×1080 全高清"),
            ],
            on_select=self._on_live_device_or_res_change,
        )
        self.live_swap_switch = workspace_switch(label="实时换脸", value=True, on_change=self._on_live_param_change)
        self.live_mirror_switch = workspace_switch(label="镜像", value=True, on_change=self._on_live_param_change)
        self.live_fps_text = ft.Text("待机", size=11.5, weight=ft.FontWeight.W_600, color="#E6EDF3", no_wrap=True)
        self.live_fps_pill = ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.SPEED_ROUNDED, size=13.5, color="#58A6FF"),
                    self.live_fps_text,
                ],
                spacing=5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor="#CC131822",
            border=ft.Border.all(1, "#38FFFFFF"),
            border_radius=999,
            padding=ft.Padding.symmetric(horizontal=10, vertical=4),
        )

        self.live_frame_img = ft.Image(
            src=_TRANSPARENT_1PX_PNG,
            fit=ft.BoxFit.CONTAIN,
            expand=True,
            gapless_playback=True,
            visible=False,
        )
        self.live_empty_title = ft.Text("摄像头实时换脸待机中", size=14, weight=ft.FontWeight.W_600)
        self.live_empty_sub = ft.Text(
            "先在上方选择一张源参考人脸，点击下方「开启实时摄像头」即可零积压实时预览",
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.live_empty_hint = ft.Column(
            [
                ft.Icon(ft.Icons.VIDEOCAM_OUTLINED, size=46, color=ft.Colors.ON_SURFACE_VARIANT),
                self.live_empty_title,
                self.live_empty_sub,
            ],
            spacing=6,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.live_snapshot_btn = WorkspaceActionPill(
            "抓拍",
            ft.Icons.CAMERA_ALT_ROUNDED,
            self._on_live_snapshot,
            disabled=True,
            tooltip="将当前实时换脸画面保存为高清照片",
        )
        self.live_record_btn = WorkspaceActionPill(
            "录制视频",
            ft.Icons.FIBER_MANUAL_RECORD_ROUNDED,
            self._on_live_toggle_record,
            disabled=True,
            tooltip="将实时换脸画面录制成 MP4 视频",
        )
        self.live_stream_btn = WorkspaceActionPill(
            "直播推流",
            ft.Icons.PODCASTS_ROUNDED,
            self._on_live_stream_btn_click,
            tooltip="配置并开启本地 OBS 免配置直连流或 RTMP / SRT / UDP 直播推流",
        )
        self.live_copy_stream_btn = WorkspaceActionPill(
            "复制流地址",
            ft.Icons.CONTENT_COPY_ROUNDED,
            self._on_copy_active_stream_url,
            visible=False,
            tooltip="复制当前直播推流地址（粘贴到 OBS 媒体源或 VLC 即可打开）",
        )
        self._active_stream_copy_url: str = ""
        self.live_immersive_btn = WorkspaceActionPill(
            "纯净视图",
            ft.Icons.FULLSCREEN_ROUNDED,
            self._on_toggle_immersive_live,
            tooltip="切换无侧栏纯净大画面，便于 OBS 或视频会议窗口采集",
        )

        self.live_stage = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        self.camera_dropdown,
                        ft.IconButton(
                            icon=ft.Icons.REFRESH_ROUNDED,
                            icon_size=18,
                            width=34,
                            height=34,
                            padding=0,
                            tooltip="重新扫描可用摄像头",
                            on_click=self._on_refresh_cameras,
                        ),
                        self.cam_res_dropdown,
                        self.live_swap_switch,
                        self.live_mirror_switch,
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                SurfaceContainer(
                    surface_role="panel",
                    expand=True,
                    bgcolor="#0E1117",
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=12,
                    padding=8,
                    clip_behavior=ft.ClipBehavior.HARD_EDGE,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Stack(
                        controls=[
                            ft.Container(content=self.live_empty_hint, alignment=ft.Alignment.CENTER, expand=True),
                            ft.Container(content=self.live_frame_img, alignment=ft.Alignment.CENTER, expand=True),
                            ft.Container(content=self.live_fps_pill, top=8, right=10),
                        ],
                        expand=True,
                    ),
                ),
                ft.Row(
                    controls=[
                        self.live_snapshot_btn,
                        self.live_record_btn,
                        self.live_stream_btn,
                        self.live_copy_stream_btn,
                        self.live_immersive_btn,
                        ft.Text(
                            "支持一键直推 OBS / B站 / 抖音 (RTMP·SRT·UDP·本地流) 或纯净窗口采集",
                            size=11,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                            expand=True,
                            text_align=ft.TextAlign.RIGHT,
                            no_wrap=True,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            expand=True,
            spacing=8,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.left_column = ft.Container(
            padding=ft.Padding.only(top=6),
            expand=True,
            content=ft.Column(
                controls=[
                    self.image_stage,
                    self.video_stage,
                    self.live_stage,
                ],
                expand=True,
                spacing=6,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        # ---- 右侧：参数与输出设置面板 ----
        saved_model_key = self.config_service.get_config_value("face_swap_model_key", DEFAULT_FACE_SWAP_MODEL_KEY)
        if saved_model_key not in FACE_SWAP_MODELS:
            saved_model_key = DEFAULT_FACE_SWAP_MODEL_KEY

        self.model_dropdown = workspace_dropdown(
            label="换脸模型套件",
            value=saved_model_key,
            expand=True,
            dense=True,
            options=[
                ft.dropdown.Option(key=k, text=info.display_name)
                for k, info in FACE_SWAP_MODELS.items()
            ],
            on_select=self._on_model_dropdown_change,
        )
        self.model_status_pill = status_pill("检查中…", tone="neutral")
        self.model_hint_text = ft.Text(
            "默认优先从 ModelScope 拉取，不可用时自动回退 HuggingFace 镜像",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

        self.target_mode_dropdown = workspace_dropdown(
            label="目标人脸匹配策略",
            value="largest",
            expand=True,
            dense=True,
            options=[
                ft.dropdown.Option("largest", "仅替换画面主脸（面积最大）"),
                ft.dropdown.Option("all", "替换画面中全部人脸"),
                ft.dropdown.Option("index", "按左起序号指定单人（#1 / #2…）"),
                ft.dropdown.Option("reference", "按参考照片锁定特定人物（防交叉走位）"),
            ],
            on_select=self._on_target_mode_change,
        )
        self.target_index_dropdown = workspace_dropdown(
            label="左起目标人物序号",
            value="0",
            expand=True,
            dense=True,
            options=[ft.dropdown.Option(str(i), f"左起第 {i + 1} 人 (#{i + 1})") for i in range(8)],
        )
        self.target_index_row = ft.Row([self.target_index_dropdown], visible=False)
        self.target_ref_text = ft.Text("未选择被替换人参考脸", size=11, color=ft.Colors.ON_SURFACE_VARIANT, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS)
        self.target_ref_row = ft.Row(
            controls=[
                self.target_ref_text,
                ft.TextButton("选择参考脸", icon=ft.Icons.PERSON_SEARCH_ROUNDED, on_click=self._on_pick_target_ref_face),
            ],
            spacing=6,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.keep_mouth_switch = workspace_switch(
            label="保留真实说话口型 (Mouth Mask)",
            value=self.active_tab in {"video", "live"},
            on_change=self._on_live_param_change,
        )
        default_enhance = (saved_model_key == "inswapper_128_gfpgan") and (self.active_tab != "live")
        self.enhance_switch = workspace_switch(
            label="GFPGAN 512×512 高清五官修复",
            value=default_enhance,
            on_change=self._on_enhance_switch_change,
        )
        self.enhance_weight_label = ft.Text("五官修复融合度: 0.75", size=12)
        self.enhance_weight_slider = ft.Slider(
            min=0.2,
            max=1.0,
            divisions=16,
            value=0.75,
            label="{value}",
            on_change=self._on_slider_change,
        )
        self.enhance_weight_box = ft.Column(
            [self.enhance_weight_label, self.enhance_weight_slider],
            spacing=0,
            tight=True,
            visible=default_enhance,
        )

        self.color_corr_label = ft.Text("肤色与现场光照自适应: 0.45", size=12)
        self.color_corr_slider = ft.Slider(
            min=0.0,
            max=1.0,
            divisions=20,
            value=0.45,
            label="{value}",
            on_change=self._on_slider_change,
        )

        self.detect_interval_dropdown = workspace_dropdown(
            label="帧间防抖与跳帧检测",
            value="2",
            expand=True,
            dense=True,
            options=[
                ft.dropdown.Option("1", "逐帧全精度检测 + EMA 防抖（最高跟脸精度）"),
                ft.dropdown.Option("2", "每 2 帧全精度检测 + 光流防抖（推荐平衡）"),
                ft.dropdown.Option("3", "每 3 帧检测 + 光流防抖跟踪"),
            ],
            on_select=self._on_live_param_change,
        )
        self.detect_interval_row = ft.Row([self.detect_interval_dropdown])

        self.watermark_switch = workspace_switch(
            label="画面右下角叠加 AI 生成标识",
            value=False,
            on_change=self._on_live_param_change,
        )

        self.output_options = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
        )
        self.output_dir_input = self.output_options.path_input

        self.mapping_override_text = ft.Text(
            "",
            size=11.5,
            color=ft.Colors.ON_SURFACE,
            expand=True,
        )
        self.mapping_override_banner = SurfaceContainer(
            surface_role="card",
            visible=False,
            bgcolor=ft.Colors.with_opacity(0.14, ft.Colors.GREEN),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, ft.Colors.GREEN)),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=10, vertical=7),
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.VERIFIED_ROUNDED, size=16, color=ft.Colors.GREEN),
                    self.mapping_override_text,
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        self.right_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Text("默认源人脸", size=13, weight=ft.FontWeight.W_600),
                    self.source_card,
                    ft.Divider(height=6, color=ft.Colors.OUTLINE_VARIANT),
                    ft.Row(
                        [
                            ft.Text("模型与推理", size=13, weight=ft.FontWeight.W_600),
                            ft.Container(expand=True),
                            self.model_status_pill,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row([self.model_dropdown]),
                    self.model_hint_text,
                    ft.Divider(height=6, color=ft.Colors.OUTLINE_VARIANT),
                    ft.Text("目标与画质控制", size=13, weight=ft.FontWeight.W_600),
                    self.mapping_override_banner,
                    ft.Row([self.target_mode_dropdown]),
                    self.target_index_row,
                    self.target_ref_row,
                    self.keep_mouth_switch,
                    self.enhance_switch,
                    self.enhance_weight_box,
                    self.color_corr_label,
                    self.color_corr_slider,
                    self.detect_interval_row,
                    self.watermark_switch,
                    ft.Divider(height=6, color=ft.Colors.OUTLINE_VARIANT),
                    self.output_options,
                ],
                spacing=7,
                scroll=ft.ScrollMode.AUTO,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        self.split_row = ResizableSplitRow(
            left=self.left_column,
            right=self.right_panel,
            page=self._page,
            initial_ratio=0.65,
            min_left_px=380,
            min_right_px=290,
            expand=True,
            on_ratio_change=self._on_split_ratio_change,
        )

        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.progress_text = ft.Text("就绪 · 请先选择一张源参考人脸照片", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.cancel_button = ft.OutlinedButton(
            "取消任务",
            icon=ft.Icons.STOP_CIRCLE_OUTLINED,
            visible=False,
            on_click=self._on_cancel_task_click,
        )
        self.process_button = ft.FilledButton(
            "开始图片换脸",
            icon=ft.Icons.FACE_RETOUCHING_NATURAL_ROUNDED,
            disabled=True,
            on_click=self._on_primary_action_click,
        )
        self.footer_bar = pinned_action_bar(
            self.progress_text,
            [self.cancel_button, self.process_button],
            progress_bar=self.progress_bar,
        )

        self.content = ft.Column(
            controls=[
                self.header_bar,
                ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                self.split_row,
                self.footer_bar,
            ],
            expand=True,
            spacing=8,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    # -------------------------------------------------------------------------
    # 标签页切换、状态同步与拖拽接入
    # -------------------------------------------------------------------------

    def _on_toggle_right_sidebar(self, _e=None) -> None:
        self._sidebar_collapsed = not self._sidebar_collapsed
        self.right_panel.visible = not self._sidebar_collapsed
        self.toggle_sidebar_btn._text_ctrl.value = "展开参数" if self._sidebar_collapsed else "收起参数"
        self._rerender_current_canvas_for_layout(do_update=False)
        self.safe_update_controls()

    def _on_split_ratio_change(self, _ratio: float) -> None:
        now = time.monotonic()
        if now - self._last_resize_ts < 0.06:
            return
        self._last_resize_ts = now
        self._rerender_current_canvas_for_layout()

    def _compute_canvas_max_wh(self, mode: str) -> tuple[int, int]:
        win = getattr(self._page, "window", None) if self._page is not None else None
        raw_w = getattr(self._page, "width", None) or getattr(win, "width", None) or 1120
        raw_h = getattr(self._page, "height", None) or getattr(win, "height", None) or 740
        win_w = float(raw_w) if isinstance(raw_w, (int, float)) and raw_w > 200 else 1120.0
        win_h = float(raw_h) if isinstance(raw_h, (int, float)) and raw_h > 200 else 740.0

        usable_total_w = max(360.0, win_w - 120.0)
        if self._sidebar_collapsed or not self.right_panel.visible:
            avail_w = usable_total_w - 24.0
        else:
            ratio = float(getattr(self.split_row, "ratio", 0.65) or 0.65)
            avail_w = usable_total_w * ratio - 28.0

        # 顶栏(46) + 舞台工具栏(38) + 单行映射条(52) + 底栏(52) + 间距与外框(~56)
        chrome_h = 282.0 if mode == "video" else 252.0
        avail_h = win_h - chrome_h

        max_w = int(max(240.0, min(980.0, avail_w)))
        max_h = int(max(132.0, min(620.0, avail_h)))
        return max_w, max_h

    def _rerender_current_canvas_for_layout(self, *, do_update: bool = True) -> None:
        if self._processing:
            return
        if self.active_tab == "image" and self.target_image_files:
            p = self.target_image_files[max(0, min(self.active_image_idx, len(self.target_image_files) - 1))]
            st = self._image_states.get(str(p.resolve()))
            if st is not None:
                self._render_image_canvas_and_strip(p, st)
                if do_update:
                    self.safe_update_controls(self.image_workspace_box)
        elif self.active_tab == "video" and self.target_video_files:
            vp = self.target_video_files[max(0, min(self.active_video_idx, len(self.target_video_files) - 1))]
            vst = self._video_states.get(str(vp.resolve()))
            if vst is not None:
                self._render_video_canvas_and_strip(vp, vst)
                if do_update:
                    self.safe_update_controls(self.video_workspace_box)

    def switch_tab(self, tab_key: str) -> None:
        if tab_key not in {"image", "video", "live"}:
            return
        self._set_mode_tab(tab_key)
        self._on_tab_changed(tab_key)

    def _on_tab_changed(self, tab_key: str) -> None:
        if self._immersive_live and tab_key != "live":
            self._set_immersive_mode(False)
        self.active_tab = tab_key
        if not self._processing:
            self._drop_inactive_preview_buffers(keep_tab=tab_key)
            if tab_key == "image" and self.target_image_files:
                self._refresh_active_image_workspace(auto_detect=True)
            elif tab_key == "video" and self.target_video_files:
                self._refresh_active_video_workspace(auto_detect=True)
        if tab_key in {"video", "live"} and not self._processing:
            # 视频与实时讲话默认推荐开启口型保留（用户仍可随时手动关）
            if not getattr(self, "_user_toggled_mouth", False):
                self.keep_mouth_switch.value = True
            if tab_key == "live":
                # 实时摄像头默认关闭 512x512 GFPGAN 重型超分（单帧 ~850ms 会把帧率拖到 1 FPS）
                if not getattr(self, "_user_toggled_live_enhance", False) and self.enhance_switch.value:
                    self.enhance_switch.value = False
                    self.enhance_weight_box.visible = False
                if not getattr(self, "_user_toggled_interval", False):
                    self.detect_interval_dropdown.value = "2"
                self._on_live_param_change()
                if not getattr(self, "_cameras_probed_once", False):
                    self._cameras_probed_once = True
                    self._schedule_bg_coro(self._silent_init_camera_names())
            elif tab_key == "video" and not getattr(self, "_user_toggled_interval", False):
                self.detect_interval_dropdown.value = "2"
                if (self.model_dropdown.value == "inswapper_128_gfpgan") and not getattr(self, "_user_toggled_offline_enhance", False):
                    self.enhance_switch.value = True
                    self.enhance_weight_box.visible = True
        elif tab_key == "image" and not self._processing:
            if not getattr(self, "_user_toggled_mouth", False):
                self.keep_mouth_switch.value = False
            if (self.model_dropdown.value == "inswapper_128_gfpgan") and not getattr(self, "_user_toggled_offline_enhance", False):
                self.enhance_switch.value = True
                self.enhance_weight_box.visible = True
        self._sync_tab_visibility(do_update=True)

    def _sync_mapping_override_banner(self) -> None:
        bound_cnt = 0
        if self.active_tab == "image" and self.target_image_files:
            idx = max(0, min(self.active_image_idx, len(self.target_image_files) - 1))
            st = self._image_states.get(str(self.target_image_files[idx].resolve()))
            if st:
                bound_cnt = sum(1 for s in st.slots if s.bound_source is not None)
        elif self.active_tab == "video" and self.target_video_files:
            idx = max(0, min(self.active_video_idx, len(self.target_video_files) - 1))
            vst = self._video_states.get(str(self.target_video_files[idx].resolve()))
            if vst:
                bound_cnt = sum(1 for s in vst.roster_slots if s.bound_source is not None)

        if bound_cnt > 0 and self.active_tab in {"image", "video"}:
            self.mapping_override_text.value = (
                f"当前文件已绑定 {bound_cnt} 组一对一人脸映射，将精准按绑定关系换脸（未绑定人物保留原脸）"
            )
            self.mapping_override_banner.visible = True
        else:
            self.mapping_override_banner.visible = False

    def _sync_tab_visibility(self, *, do_update: bool = True) -> None:
        self.image_stage.visible = self.active_tab == "image"
        self.video_stage.visible = self.active_tab == "video"
        self.live_stage.visible = self.active_tab == "live"
        self.detect_interval_row.visible = self.active_tab in {"video", "live"}
        self._sync_mapping_override_banner()

        if self.active_tab == "image":
            self.selected_files = list(self.target_image_files)
            self.process_button.content = "开始图片换脸"
            self.process_button.icon = ft.Icons.FACE_RETOUCHING_NATURAL_ROUNDED
            self.process_button.disabled = self._processing or not self.has_input()
        elif self.active_tab == "video":
            self.selected_files = list(self.target_video_files)
            self.process_button.content = "开始视频换脸"
            self.process_button.icon = ft.Icons.MOVIE_FILTER_ROUNDED
            self.process_button.disabled = self._processing or not self.has_input()
        else:
            if self.live_runner.is_running:
                self.process_button.content = "停止实时摄像头"
                self.process_button.icon = ft.Icons.VIDEOCAM_OFF_ROUNDED
                self.process_button.disabled = False
            else:
                self.process_button.content = "开启实时摄像头"
                self.process_button.icon = ft.Icons.VIDEOCAM_ROUNDED
                self.process_button.disabled = self._processing

        if do_update:
            self.safe_update_controls()

    def _refresh_model_badge(self, *, do_update: bool = True) -> None:
        try:
            store = get_model_store(self.config_service)
            key = self.model_dropdown.value or DEFAULT_FACE_SWAP_MODEL_KEY
            spec = store.catalog.get(f"faceswap:{key}")
            if spec is not None:
                state, _ = store.inventory(spec)
                if state == "downloaded":
                    dev = self.swap_service.get_device_label() if (self.swap_service and self._loaded_model_key == key) else "本地已就绪"
                    self.model_status_pill.content.value = dev
                    self.model_status_pill.bgcolor = ft.Colors.with_opacity(0.16, ft.Colors.GREEN)
                elif state == "partial":
                    self.model_status_pill.content.value = "待续传"
                    self.model_status_pill.bgcolor = ft.Colors.with_opacity(0.16, ft.Colors.AMBER)
                else:
                    self.model_status_pill.content.value = f"按需下载 (~{spec.size_mb}MB)"
                    self.model_status_pill.bgcolor = ft.Colors.SURFACE_CONTAINER_HIGH
        except Exception:
            pass
        if do_update:
            self.safe_update_controls(self.model_status_pill)

    def add_files(self, files: list) -> None:
        """接收外部拖入或跨工具流转的图片/视频文件。"""
        paths = _coerce_paths(files)
        imgs: List[Path] = []
        vids: List[Path] = []
        for p in paths:
            if p.is_dir():
                for child in sorted(p.iterdir()):
                    if child.is_file():
                        ext = child.suffix.lower()
                        if ext in IMAGE_EXTENSIONS:
                            imgs.append(child)
                        elif ext in VIDEO_EXTENSIONS:
                            vids.append(child)
            elif p.is_file():
                ext = p.suffix.lower()
                if ext in IMAGE_EXTENSIONS:
                    imgs.append(p)
                elif ext in VIDEO_EXTENSIONS:
                    vids.append(p)

        # 若尚未设置源人脸且仅拖入单张图片，而在视频/实时标签页下，直接作为源人脸；在图片页若已有源人脸则进目标列表
        if self.source_path is None and len(imgs) == 1 and (self.active_tab in {"video", "live"} or not vids):
            if self.active_tab in {"video", "live"}:
                self._set_source_face_path(imgs[0])
                imgs = []

        if vids:
            existing = {x.resolve() for x in self.target_video_files}
            for v in vids:
                if v.resolve() not in existing:
                    self.target_video_files.append(v)
                    existing.add(v.resolve())
            self._rebuild_video_list()
            if self.active_tab != "video":
                self.switch_tab("video")
        if imgs:
            existing = {x.resolve() for x in self.target_image_files}
            for im in imgs:
                if im.resolve() not in existing:
                    self.target_image_files.append(im)
                    existing.add(im.resolve())
            self._rebuild_image_list()
            if not vids and self.active_tab != "image":
                self.switch_tab("image")
        self._sync_tab_visibility(do_update=True)

    # -------------------------------------------------------------------------
    # 合规授权确认弹窗（首次使用时确认一次并持久化）
    # -------------------------------------------------------------------------

    async def _ensure_responsible_use_consent(self) -> bool:
        if self.config_service.get_config_value("face_swap_consent_accepted", False):
            return True

        fut = asyncio.get_running_loop().create_future()

        dlg: Optional[ft.AlertDialog] = None

        def _accept(_e=None) -> None:
            self.config_service.set_config_value("face_swap_consent_accepted", True)
            if not fut.done():
                fut.set_result(True)
            close_dialog(self._page, dlg)

        def _decline(_e=None) -> None:
            if not fut.done():
                fut.set_result(False)
            close_dialog(self._page, dlg)

        body = ft.Column(
            controls=[
                ft.Text(
                    "请确认您对所处理的肖像素材拥有合法授权，并遵守以下合规准则：",
                    size=13,
                    weight=ft.FontWeight.W_600,
                ),
                ft.Text(
                    "1. 仅限用于已获本人知情同意的影视创作、娱乐演示、隐私脱敏与技术研究；\n"
                    "2. 严禁用于冒充他人身份、绕过生物识别核验、制作虚假新闻或侵害他人肖像权/名誉权；\n"
                    "3. 全程在您的设备本地离线运算，不会上传任何人脸照片或视频数据，导出的媒体元数据将自动标注 AI 生成标识。",
                    size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
            ],
            spacing=8,
            tight=True,
        )
        dlg = workspace_dialog(
            self._page,
            title="AI 换脸合规与肖像授权确认",
            icon=ft.Icons.VERIFIED_USER_ROUNDED,
            width=480,
            content=body,
            actions=[
                ft.TextButton("取消", on_click=_decline),
                ft.FilledButton("我已知晓并承诺合规使用", icon=ft.Icons.CHECK_ROUNDED, on_click=_accept),
            ],
            on_close=_decline,
        )
        self._page.show_dialog(dlg)
        return await fut

    # -------------------------------------------------------------------------
    # 模型准备、加载与源人脸特征缓存
    # -------------------------------------------------------------------------

    async def _ensure_models_downloaded_and_loaded(self) -> FaceSwapService:
        key = self.model_dropdown.value or DEFAULT_FACE_SWAP_MODEL_KEY
        if self.enhance_switch.value and key == "inswapper_128_fp16":
            key = "inswapper_128_gfpgan"
            self.model_dropdown.value = key

        store = get_model_store(self.config_service)
        spec = store.catalog[f"faceswap:{key}"]
        missing_res = [r for r in spec.resources if not r.existing()]
        if missing_res:
            if not await self.confirm_download([spec]):
                raise InterruptedError("已取消模型下载")
            job = store.start(spec.id)
            while job.state in ACTIVE_DOWNLOAD_STATES:
                if self._left_tool or self.should_cancel:
                    raise InterruptedError("已停止等待模型下载")
                self.show_model_progress(f"下载 {spec.name} · {job.message}")
                await asyncio.sleep(0.25)
            if job.state != "complete":
                raise RuntimeError(f"模型下载失败：{job.message}")

        want_enh = bool(self.enhance_switch.value)
        info = FACE_SWAP_MODELS[key]
        if self.swap_service is not None:
            same_swap = (
                FACE_SWAP_MODELS.get(self._loaded_model_key or "", info).swap_filename
                == info.swap_filename
            )
            enh_satisfied = (not want_enh) or self.swap_service.has_enhancer
            if same_swap and enh_satisfied:
                self._loaded_model_key = key
                self._resident_ids = {f"faceswap:{key}"}
                return self.swap_service

        self.show_model_progress("正在初始化本地 ONNX 换脸引擎…")
        if self.swap_service is not None:
            self.swap_service.unload()
            self.swap_service = None

        model_dir = self.config_service.get_models_dir() / "face_swap"
        det_p = model_dir / info.det_filename
        rec_p = model_dir / info.rec_filename
        swap_p = model_dir / info.swap_filename
        enh_p: Optional[Path] = None
        if want_enh:
            enh_name = info.enhance_filename or "GFPGANv1.4.onnx"
            cand = model_dir / enh_name
            if cand.is_file():
                enh_p = cand

        svc = await asyncio.to_thread(
            FaceSwapService,
            det_p,
            rec_p,
            swap_p,
            enh_p,
            self.config_service,
        )
        self.swap_service = svc
        self._loaded_model_key = key
        self._resident_ids = {f"faceswap:{key}"}
        # 若切换了底模（如 FP16 <-> FP32），其 emap 可能不同，需重新投影潜向量
        self._cached_source_profile = None
        self._cached_source_key = None
        self._refresh_model_badge(do_update=True)
        return svc

    async def _resolve_source_profile(self, svc: FaceSwapService) -> SourceFaceProfile:
        if self.source_path is None or not self.source_path.is_file():
            raise ValueError("请先在上方选择一张源参考人脸照片")
        mtime = self.source_path.stat().st_mtime_ns
        cache_key = (str(self.source_path), mtime, self.source_face_index, self._loaded_model_key)
        if self._cached_source_profile is not None and self._cached_source_key == cache_key:
            return self._cached_source_profile

        def _extract() -> SourceFaceProfile:
            bgr = imread_unicode(self.source_path)
            sort_mode = "largest" if self.source_face_index == 0 else "left_to_right"
            return svc.extract_source_face(bgr, face_index=self.source_face_index, sort_by=sort_mode)

        profile = await asyncio.to_thread(_extract)
        self._cached_source_profile = profile
        self._cached_source_key = cache_key

        crop_url = encode_frame_jpeg_data_url(profile.preview_crop_bgr, quality=90, max_side=128)
        if crop_url:
            self.source_avatar_img.src = crop_url
            self.source_avatar_img.visible = True
            self._register_source_choice(
                label=f"{self.source_path.stem}" + (f" (#{self.source_face_index + 1})" if self.source_face_index > 0 else ""),
                path=self.source_path,
                profile=profile,
                avatar_url=crop_url,
            )
        self.source_sub_text.value = f"已提取 512 维身份特征 · 检测置信度 {profile.score * 100:.1f}%"
        self.safe_update_controls(self.source_card)
        return profile

    async def _resolve_target_ref_embedding(self, svc: FaceSwapService) -> Optional[np.ndarray]:
        if self.target_mode_dropdown.value != "reference":
            return None
        if self.target_ref_path is None or not self.target_ref_path.is_file():
            raise ValueError("「按参考照片锁定特定人物」模式下，请先选择被替换人的参考脸照片")
        if self._cached_target_ref_emb is not None:
            return self._cached_target_ref_emb

        def _extract_ref() -> np.ndarray:
            bgr = imread_unicode(self.target_ref_path)
            return svc.extract_reference_embedding(bgr, face_index=0)

        self._cached_target_ref_emb = await asyncio.to_thread(_extract_ref)
        return self._cached_target_ref_emb

    # -------------------------------------------------------------------------
    # 文件与参数交互事件
    # -------------------------------------------------------------------------

    async def _on_pick_source_face(self, _e=None) -> None:
        files = await pick_files(
            self._page,
            dialog_title="选择源参考人脸照片（要换上去的脸）",
            allowed_extensions=["jpg", "jpeg", "jfif", "png", "webp", "bmp"],
            allow_multiple=False,
        )
        picked_paths = _coerce_paths(files)
        if picked_paths:
            self._set_source_face_path(picked_paths[0])
            if self._models_downloaded_locally():
                try:
                    svc = await self._ensure_models_downloaded_and_loaded()
                    src_bgr, _, _, _ = await asyncio.to_thread(_read_image_preview_capped, picked_paths[0], 1280)
                    if src_bgr is not None:
                        faces = await asyncio.to_thread(svc.detect_faces, src_bgr, det_thresh=0.45)
                        self.source_idx_row.visible = len(faces) > 1
                    await self._resolve_source_profile(svc)
                    if self.live_runner.is_running and self._cached_source_profile is not None:
                        self.live_runner.update_params(service=svc, source=self._cached_source_profile)
                except Exception as exc:
                    self._show_toast(f"源人脸检测提示：{exc}")
                finally:
                    self.progress_bar.visible = False
                    self.progress_text.visible = True
                    if (self.progress_text.value or "").startswith(("正在初始化", "正在准备", "下载 ")):
                        self.progress_text.value = "源人脸已就绪"
                    self.safe_update_controls(self.source_card, self.footer_bar)

    def _set_source_face_path(self, path: Path) -> None:
        self.source_path = path
        self.source_face_index = 0
        self.source_idx_dropdown.value = "0"
        self.source_idx_row.visible = False
        self._cached_source_profile = None
        self._cached_source_key = None
        self.source_title_text.value = f"默认源脸：{path.name}"
        self.source_sub_text.value = f"{format_file_size(path.stat().st_size)} · 512 维特征自动缓存复用"
        self.clear_source_btn.visible = True
        try:
            thumb_bgr, _, _, _ = _read_image_preview_capped(path, max_side=192)
            if thumb_bgr is not None:
                url = encode_frame_jpeg_data_url(thumb_bgr, quality=85, max_side=96)
                if url:
                    self.source_avatar_img.src = url
                    self.source_avatar_img.visible = True
        except Exception:
            pass
        self.progress_text.value = "源人脸已就绪"
        self._sync_tab_visibility(do_update=True)

    def _on_clear_source(self, _e=None) -> None:
        self.source_path = None
        self.source_face_index = 0
        self.source_idx_row.visible = False
        self._cached_source_profile = None
        self._cached_source_key = None
        self.source_avatar_img.visible = False
        self.clear_source_btn.visible = False
        self.source_title_text.value = "未选默认源脸（可直接在画面点选）"
        self.source_sub_text.value = "单人快换选此项；多人可在左图点选分别绑定"
        self._sync_tab_visibility(do_update=True)

    def _on_source_face_idx_change(self, _e=None) -> None:
        self.source_face_index = int(self.source_idx_dropdown.value or "0")
        self._cached_source_profile = None
        self._cached_source_key = None
        if self.source_path is not None and self._models_downloaded_locally():
            self._schedule_bg_coro(self._refresh_top_source_after_idx_change())

    async def _refresh_top_source_after_idx_change(self) -> None:
        try:
            svc = await self._ensure_models_downloaded_and_loaded()
            await self._resolve_source_profile(svc)
            if self.live_runner.is_running and self._cached_source_profile is not None:
                self.live_runner.update_params(service=svc, source=self._cached_source_profile)
        except Exception:
            pass

    async def _on_pick_target_ref_face(self, _e=None) -> None:
        files = await pick_files(
            self._page,
            dialog_title="选择画面中要被替换的目标人物参考脸",
            allowed_extensions=["jpg", "jpeg", "jfif", "png", "webp", "bmp"],
            allow_multiple=False,
        )
        picked_paths = _coerce_paths(files)
        if picked_paths:
            p = picked_paths[0]
            self.target_ref_path = p
            self._cached_target_ref_emb = None
            self.target_ref_text.value = f"已选参考脸：{p.name}"
            self.safe_update_controls(self.target_ref_row)

    # -------------------------------------------------------------------------
    # 可视化点选人脸与一对一映射工作台（图片画面点选 + 视频时间轴抽帧与全片角色扫描）
    # -------------------------------------------------------------------------

    def _models_downloaded_locally(self) -> bool:
        try:
            store = get_model_store(self.config_service)
            key = self.model_dropdown.value or DEFAULT_FACE_SWAP_MODEL_KEY
            spec = store.catalog.get(f"faceswap:{key}")
            return bool(spec and store.inventory(spec)[0] == "downloaded")
        except Exception:
            return False

    def _schedule_bg_coro(self, coro) -> None:
        if not self._attached or self._disposed:
            coro.close()
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(coro)
        except RuntimeError:
            coro.close()

    def _register_source_choice(
        self,
        *,
        label: str,
        path: Optional[Path],
        profile: SourceFaceProfile,
        avatar_url: str,
    ) -> _BoundSourceChoice:
        # 将头像裁剪缩略为 88x88 轻量缓冲，池上限 8 个（总驻留 < 180KB）
        small_crop = profile.preview_crop_bgr
        if small_crop is not None and small_crop.shape[0] > 88:
            small_crop = cv2.resize(small_crop, (88, 88), interpolation=cv2.INTER_AREA)
        slim_prof = SourceFaceProfile(
            embedding_512=profile.embedding_512.copy(),
            latent_512=profile.latent_512.copy(),
            preview_crop_bgr=small_crop,
            bbox=profile.bbox.copy(),
            score=profile.score,
        )
        for existing in self._source_pool:
            sim = float(np.dot(existing.profile.embedding_512.reshape(-1), slim_prof.embedding_512.reshape(-1)))
            if sim > 0.96 and existing.label == label:
                existing.profile = slim_prof
                if avatar_url:
                    existing.avatar_url = avatar_url
                return existing
        choice = _BoundSourceChoice(
            choice_id=f"src_{len(self._source_pool) + 1}_{int(time.monotonic() * 1000) % 100000}",
            label=label,
            path=path,
            profile=slim_prof,
            avatar_url=avatar_url,
        )
        self._source_pool.insert(0, choice)
        if len(self._source_pool) > 8:
            self._source_pool = self._source_pool[:8]
        return choice

    async def _on_pick_target_images(self, _e=None) -> None:
        files = await pick_files(
            self._page,
            dialog_title="选择要换脸的目标图片",
            allowed_extensions=["jpg", "jpeg", "jfif", "png", "webp", "bmp", "tiff", "tif", "gif"],
            allow_multiple=True,
        )
        picked_paths = _coerce_paths(files)
        if picked_paths:
            existing = {x.resolve() for x in self.target_image_files}
            first_new_idx: Optional[int] = None
            for p in picked_paths:
                if p.is_file() and p.resolve() not in existing:
                    if first_new_idx is None:
                        first_new_idx = len(self.target_image_files)
                    self.target_image_files.append(p)
                    existing.add(p.resolve())
            if first_new_idx is not None:
                self.active_image_idx = first_new_idx
            self._rebuild_image_list()
            self._sync_tab_visibility(do_update=True)

    async def _on_pick_target_image_dir(self, _e=None) -> None:
        folder = await get_directory_path(self._page, dialog_title="选择包含目标图片的文件夹")
        if folder:
            root = Path(folder)
            existing = {x.resolve() for x in self.target_image_files}
            for child in sorted(root.iterdir()):
                if child.is_file() and child.suffix.lower() in IMAGE_EXTENSIONS and child.resolve() not in existing:
                    self.target_image_files.append(child)
                    existing.add(child.resolve())
            self._rebuild_image_list()
            self._sync_tab_visibility(do_update=True)

    def _on_clear_target_images(self, _e=None) -> None:
        self.target_image_files.clear()
        self._image_states.clear()
        self._drop_inactive_preview_buffers(keep_tab="video" if self.active_tab == "video" else "")
        self.active_image_idx = 0
        self.image_workspace_box.visible = False
        self.image_empty_box.visible = True
        self.image_nav_row.visible = False
        self.single_image_name_text.visible = False
        self.image_canvas_actions_row.visible = False
        self.image_clear_btn.visible = False
        self._rebuild_image_list()
        self._sync_tab_visibility(do_update=True)

    def _remove_target_image(self, index: int) -> None:
        if 0 <= index < len(self.target_image_files):
            removed = self.target_image_files.pop(index)
            self._image_states.pop(str(removed.resolve()), None)
            if self._active_image_path_key == str(removed.resolve()):
                self._active_image_bgr = None
                self._active_image_path_key = ""
                self._active_image_swapped_url = ""
            if self.active_image_idx >= len(self.target_image_files):
                self.active_image_idx = max(0, len(self.target_image_files) - 1)
            self._rebuild_image_list()
            self._sync_tab_visibility(do_update=True)

    def _step_active_image(self, delta: int) -> None:
        if not self.target_image_files:
            return
        self.active_image_idx = (self.active_image_idx + delta) % len(self.target_image_files)
        self._rebuild_image_list()
        self._sync_tab_visibility(do_update=True)

    def _on_active_image_select(self, _e=None) -> None:
        try:
            idx = int(self.active_image_dropdown.value or "0")
        except ValueError:
            idx = 0
        if 0 <= idx < len(self.target_image_files):
            self.active_image_idx = idx
            self._refresh_active_image_workspace(auto_detect=True)
            self._sync_tab_visibility(do_update=True)

    def _get_or_init_image_state(self, path: Path) -> _ImageMappingState:
        key = str(path.resolve())
        st = self._image_states.get(key)
        if st is None:
            st = _ImageMappingState()
            self._image_states[key] = st
        return st

    def _ensure_active_image_loaded(self, path: Path, st: _ImageMappingState) -> Optional[np.ndarray]:
        key = str(path.resolve())
        if self._active_image_path_key != key or self._active_image_bgr is None:
            self._active_image_bgr = None
            self._active_image_swapped_url = ""
            st.showing_swapped_preview = False
            if path.is_file():
                try:
                    bgr, ow, oh, sc = _read_image_preview_capped(path, max_side=1280)
                    self._active_image_bgr = bgr
                    self._active_image_path_key = key if bgr is not None else ""
                    if bgr is not None:
                        st.orig_w, st.orig_h = ow, oh
                        st.preview_h, st.preview_w = bgr.shape[:2]
                        st.preview_scale = sc
                except Exception:
                    self._active_image_bgr = None
                    self._active_image_path_key = ""
        return self._active_image_bgr

    def _rebuild_image_list(self) -> None:
        rows: List[ft.Control] = []
        dd_opts: List[ft.dropdown.Option] = []
        total = len(self.target_image_files)
        if total > 0:
            self.active_image_idx = max(0, min(self.active_image_idx, total - 1))
        else:
            self.active_image_idx = 0

        for idx, path in enumerate(self.target_image_files):
            size_str = format_file_size(path.stat().st_size) if path.exists() else ""
            st = self._image_states.get(str(path.resolve()))
            b_cnt = sum(1 for s in st.slots if s.bound_source is not None) if st else 0
            tag_suffix = f" [已绑{b_cnt}人]" if b_cnt > 0 else ""
            dd_opts.append(ft.dropdown.Option(str(idx), f"{idx + 1}/{total} · {path.name}{tag_suffix}"))
            row = SurfaceContainer(
                surface_role="card",
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                ink=True,
                on_click=lambda _e, i=idx: self._select_image_by_index(i),
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.IMAGE_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                        ft.Text(path.name + tag_suffix, size=12, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.Text(size_str, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.IconButton(
                            icon=ft.Icons.CLOSE_ROUNDED,
                            icon_size=15,
                            width=26,
                            height=26,
                            padding=0,
                            tooltip="移除",
                            on_click=lambda _e, i=idx: self._remove_target_image(i),
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            rows.append(row)

        self.image_file_list.set_items(rows)
        self.image_count_text.value = f"已选 {total} 张图片" if total else "未选择目标图片"
        self.active_image_dropdown.options = dd_opts
        if total > 0:
            self.active_image_dropdown.value = str(self.active_image_idx)
            cur_name = self.target_image_files[self.active_image_idx].name
            self.single_image_name_text.value = cur_name
        self.single_image_name_text.visible = total == 1
        self.image_nav_row.visible = total > 1
        self.image_empty_box.visible = total == 0
        self.image_workspace_box.visible = total > 0
        self.image_canvas_actions_row.visible = total > 0
        self.image_clear_btn.visible = total > 0
        if total > 0 and self.active_tab == "image":
            self._refresh_active_image_workspace(auto_detect=True)

    def _select_image_by_index(self, idx: int) -> None:
        if 0 <= idx < len(self.target_image_files):
            self.active_image_idx = idx
            self.active_image_dropdown.value = str(idx)
            self._refresh_active_image_workspace(auto_detect=True)
            self._sync_tab_visibility(do_update=True)

    def _refresh_active_image_workspace(self, *, auto_detect: bool = False) -> None:
        if not self.target_image_files:
            return
        path = self.target_image_files[self.active_image_idx]
        st = self._get_or_init_image_state(path)
        bgr = self._ensure_active_image_loaded(path, st)
        self._render_image_canvas_and_strip(path, st)
        if auto_detect and not st.detected and bgr is not None and self._models_downloaded_locally():
            self._schedule_bg_coro(self._detect_active_image_faces(path, silent=True))

    async def _detect_active_image_faces(self, path: Path, *, silent: bool = False) -> None:
        st = self._get_or_init_image_state(path)
        bgr = self._ensure_active_image_loaded(path, st)
        if bgr is None:
            if not silent:
                self._show_toast(f"无法读取图片：{path.name}")
            return
        preview_snap = bgr
        inv_sc = 1.0 / max(1e-6, st.preview_scale)
        try:
            svc = await self._ensure_models_downloaded_and_loaded()
            discovered = await asyncio.to_thread(svc.discover_image_faces, preview_snap, det_thresh=0.45)
            old_slots = list(st.slots)
            new_slots: List[_TargetSlot] = []
            for idx, df in enumerate(discovered, 1):
                if df.preview_crop_bgr.shape[0] > 88:
                    df.preview_crop_bgr = cv2.resize(df.preview_crop_bgr, (88, 88), interpolation=cv2.INTER_AREA)
                av_url = encode_frame_jpeg_data_url(df.preview_crop_bgr, quality=86, max_side=88) or _TRANSPARENT_1PX_PNG
                matched_bound: Optional[_BoundSourceChoice] = None
                for prev in old_slots:
                    if prev.bound_source is not None:
                        sim = float(np.dot(prev.target_face.embedding_512.reshape(-1), df.embedding_512.reshape(-1)))
                        if sim >= 0.45:
                            matched_bound = prev.bound_source
                            break
                new_slots.append(
                    _TargetSlot(
                        slot_id=f"img_slot_{idx}",
                        label=f"#{idx}",
                        target_face=df,
                        avatar_url=av_url,
                        orig_bbox=(df.bbox * inv_sc).astype(np.float32),
                        bound_source=matched_bound,
                    )
                )
            st.slots = new_slots
            st.detected = True
            st.showing_swapped_preview = False
            if self.target_image_files and self.target_image_files[self.active_image_idx].resolve() == path.resolve():
                self._render_image_canvas_and_strip(path, st)
                self._sync_tab_visibility(do_update=True)
            if not silent:
                msg = f"{path.name} · 共识别到 {len(new_slots)} 张人脸，直接点击人脸框指定对应源脸" if new_slots else f"{path.name} · 未检测到清晰人脸"
                self.progress_text.value = msg
                self.safe_update_controls(self.footer_bar)
        except InterruptedError:
            pass
        except Exception as exc:
            if not silent:
                self._show_toast(f"人脸识别失败：{exc}")
        finally:
            if not self._processing:
                self.progress_bar.visible = False
                self.safe_update_controls(self.footer_bar)

    def _build_interactive_face_stack(
        self,
        frame_bgr: np.ndarray,
        box_entries: List[tuple[np.ndarray, int, _TargetSlot]],
        mode: str,
        *,
        max_w: int,
        max_h: int,
        record_video_refs: bool = False,
        on_after_slot_click: Optional[Callable[[], None]] = None,
    ) -> ft.Control:
        orig_h, orig_w = frame_bgr.shape[:2]
        if orig_h <= 0 or orig_w <= 0:
            return ft.Text("画面尺寸无效", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        scale = min(float(max_w) / float(orig_w), float(max_h) / float(orig_h))
        disp_w = max(80, int(round(orig_w * scale)))
        disp_h = max(64, int(round(orig_h * scale)))
        url = encode_frame_jpeg_data_url(frame_bgr, quality=86, max_side=max(disp_w, disp_h, 768)) or _TRANSPARENT_1PX_PNG
        if mode == "image":
            self.image_preview_img.src = url
            self.image_preview_img.visible = True

        base_img = ft.Image(
            src=url,
            width=disp_w,
            height=disp_h,
            fit=ft.BoxFit.FILL,
            gapless_playback=True,
            border_radius=ft.BorderRadius.all(6),
        )
        layers: List[ft.Control] = [base_img]
        overlay_ctrls: List[ft.Control] = []

        for bbox, slot_idx, slot in box_entries:
            x1, y1, x2, y2 = [float(v) for v in bbox[:4]]
            bx1 = max(0, min(disp_w - 16, int(round(x1 * scale))))
            by1 = max(0, min(disp_h - 16, int(round(y1 * scale))))
            bx2 = max(bx1 + 16, min(disp_w, int(round(x2 * scale))))
            by2 = max(by1 + 16, min(disp_h, int(round(y2 * scale))))
            bw = bx2 - bx1
            bh = by2 - by1

            bound = slot.bound_source
            is_bound = bound is not None
            border_col = "#2EA043" if is_bound else "#58A6FF"
            tint_col = "#1E2EA043" if is_bound else "#1258A6FF"
            short_src = (bound.label[:8] + "…" if len(bound.label) > 9 else bound.label) if is_bound else ""
            tag_str = f"{slot.label} → {short_src}" if is_bound else f"{slot.label} 点选"

            tip = (
                f"{slot.label} 已绑定「{bound.label}」（点击更换或取消）"
                if is_bound
                else f"点击为 {slot.label} 指定要替换成的源人脸"
            )

            async def _on_box_tap(_e, m: str = mode, si: int = slot_idx) -> None:
                await self._on_target_slot_click(m, si, on_changed=on_after_slot_click)

            box_ctrl = ft.Container(
                left=bx1,
                top=by1,
                width=bw,
                height=bh,
                border=ft.Border.all(2, border_col),
                bgcolor=tint_col,
                border_radius=6,
                ink=True,
                tooltip=tip,
                on_click=_on_box_tap,
            )
            # 标签胶囊独立悬浮于人脸框正上方（不受窄脸框宽度截断，也不挡住人物眼睛）
            pill_top = by1 - 20 if by1 >= 20 else by1 + 2
            pill_left = max(0, min(disp_w - 64, bx1))
            pill_ctrl = ft.Container(
                left=pill_left,
                top=pill_top,
                bgcolor="#E62EA043" if is_bound else "#DF161B22",
                border=ft.Border.all(1, border_col),
                border_radius=4,
                padding=ft.Padding.symmetric(horizontal=5, vertical=1),
                ink=True,
                tooltip=tip,
                on_click=_on_box_tap,
                content=ft.Text(
                    tag_str,
                    size=10,
                    weight=ft.FontWeight.W_600,
                    color="#FFFFFF",
                    no_wrap=True,
                ),
            )
            layers.append(box_ctrl)
            layers.append(pill_ctrl)
            overlay_ctrls.append(box_ctrl)
            overlay_ctrls.append(pill_ctrl)

        if record_video_refs:
            self._active_video_base_img = base_img
            self._active_video_box_controls = overlay_ctrls

        return ft.Stack(controls=layers, width=disp_w, height=disp_h)

    def _build_slot_mapping_card(
        self,
        mode: str,
        slot_idx: int,
        slot: _TargetSlot,
        *,
        on_avatar_seek: Optional[Callable[[], None]] = None,
        on_after_change: Optional[Callable[[], None]] = None,
    ) -> ft.Control:
        bound = slot.bound_source
        is_bound = bound is not None

        async def _on_card_tap(_e, m: str = mode, si: int = slot_idx) -> None:
            await self._on_target_slot_click(m, si, on_changed=on_after_change)

        target_avatar = ft.Image(
            src=slot.avatar_url or _TRANSPARENT_1PX_PNG,
            width=30,
            height=30,
            fit=ft.BoxFit.COVER,
            border_radius=ft.BorderRadius.all(5),
            gapless_playback=True,
        )
        if on_avatar_seek is not None:
            ts_tip = f"点击跳转到 {slot.label} 出场帧 ({_format_mmss(slot.target_face.timestamp_sec)})"
            left_avatar_wrap: ft.Control = ft.Container(
                content=target_avatar,
                width=30,
                height=30,
                border_radius=5,
                ink=True,
                tooltip=ts_tip,
                on_click=lambda _e, fn=on_avatar_seek: fn(),
            )
        else:
            left_avatar_wrap = target_avatar

        if is_bound:
            right_avatar: ft.Control = ft.Image(
                src=bound.avatar_url or _TRANSPARENT_1PX_PNG,
                width=30,
                height=30,
                fit=ft.BoxFit.COVER,
                border_radius=ft.BorderRadius.all(5),
                gapless_playback=True,
            )
            short_lbl = bound.label[:9] + "…" if len(bound.label) > 10 else bound.label
            title_txt = f"{slot.label}→{short_lbl}"
        else:
            right_avatar = ft.Container(
                width=30,
                height=30,
                border_radius=5,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                alignment=ft.Alignment.CENTER,
                content=ft.Icon(ft.Icons.PERSON_ADD_ALT_1_ROUNDED, size=14, color=ft.Colors.PRIMARY),
            )
            title_txt = f"{slot.label} 选脸"

        def _do_unbind(_e, m: str = mode, si: int = slot_idx) -> None:
            self._unbind_slot(m, si)
            if callable(on_after_change):
                on_after_change()

        card_controls: List[ft.Control] = [
            left_avatar_wrap,
            ft.Icon(
                ft.Icons.ARROW_FORWARD_ROUNDED,
                size=12,
                color=ft.Colors.GREEN if is_bound else ft.Colors.ON_SURFACE_VARIANT,
            ),
            ft.Container(
                content=ft.Row(
                    controls=[
                        right_avatar,
                        ft.Text(
                            title_txt,
                            size=11,
                            weight=ft.FontWeight.W_600 if is_bound else ft.FontWeight.W_500,
                            no_wrap=True,
                        ),
                    ],
                    spacing=5,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ink=True,
                border_radius=5,
                on_click=_on_card_tap,
            ),
        ]
        if is_bound:
            card_controls.append(
                ft.IconButton(
                    icon=ft.Icons.CLOSE_ROUNDED,
                    icon_size=13,
                    width=20,
                    height=20,
                    padding=0,
                    tooltip="取消该人物绑定",
                    on_click=_do_unbind,
                )
            )

        return SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.with_opacity(0.11, ft.Colors.GREEN) if is_bound else ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(
                1.4 if is_bound else 1,
                ft.Colors.GREEN if is_bound else ft.Colors.OUTLINE_VARIANT,
            ),
            border_radius=7,
            padding=ft.Padding.symmetric(horizontal=6, vertical=4),
            content=ft.Row(
                controls=card_controls,
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _render_image_canvas_and_strip(self, path: Path, st: _ImageMappingState) -> None:
        bgr = self._ensure_active_image_loaded(path, st)
        if bgr is None:
            self.image_canvas_holder.content = ft.Text(f"无法解码图片：{path.name}", size=12, color=ft.Colors.ERROR)
            self.image_mapping_cards_row.controls = []
            return

        max_w, max_h = self._compute_canvas_max_wh("image")
        bound_cnt = sum(1 for s in st.slots if s.bound_source is not None)
        self.image_detect_btn.visible = not st.detected

        if st.showing_swapped_preview and self._active_image_swapped_url:
            orig_h, orig_w = bgr.shape[:2]
            sc = min(float(max_w) / max(1.0, orig_w), float(max_h) / max(1.0, orig_h))
            dw, dh = max(80, int(round(orig_w * sc))), max(64, int(round(orig_h * sc)))
            self.image_canvas_holder.content = ft.Image(
                src=self._active_image_swapped_url,
                width=dw,
                height=dh,
                fit=ft.BoxFit.FILL,
                gapless_playback=True,
                border_radius=ft.BorderRadius.all(6),
            )
            self.image_preview_caption.value = "效果预览"
            self.image_preview_swap_btn.content = "返回选脸"
            self.image_preview_swap_btn.icon = ft.Icons.TAG_FACES_ROUNDED
        else:
            entries = [(s.target_face.bbox, i, s) for i, s in enumerate(st.slots)]
            self.image_canvas_holder.content = self._build_interactive_face_stack(
                bgr,
                entries,
                "image",
                max_w=max_w,
                max_h=max_h,
            )
            self.image_preview_swap_btn.content = "预览换脸"
            self.image_preview_swap_btn.icon = ft.Icons.AUTO_FIX_HIGH_ROUNDED
            if st.detected:
                self.image_preview_caption.value = (
                    f"{len(st.slots)} 人 · 已绑 {bound_cnt}" if bound_cnt > 0 else f"{len(st.slots)} 人"
                )
            else:
                self.image_preview_caption.value = "待识别"

        cards: List[ft.Control] = []
        if not st.detected:
            cards.append(
                ft.Text(
                    "点击右上角「识别人脸」即可在画面上直接点选人物分别绑定源脸",
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )
            )
        elif not st.slots:
            cards.append(ft.Text("未检测到清晰人脸", size=11, color=ft.Colors.ON_SURFACE_VARIANT))
        else:
            for i, s in enumerate(st.slots):
                cards.append(self._build_slot_mapping_card("image", i, s))

        self.image_mapping_cards_row.controls = cards
        self.image_clear_map_btn.visible = bound_cnt > 0
        self.image_sync_batch_btn.visible = bound_cnt > 0 and len(self.target_image_files) > 1
        if callable(self._zoom_dialog_refresh_cb) and self.active_tab == "image":
            self._zoom_dialog_refresh_cb()

    # ---- 视频常驻单句柄实时丝滑拖动 + 全片角色自动归并 ----

    async def _on_pick_target_videos(self, _e=None) -> None:
        files = await pick_files(
            self._page,
            dialog_title="选择要换脸的目标视频",
            allowed_extensions=["mp4", "mov", "mkv", "avi", "webm", "m4v"],
            allow_multiple=True,
        )
        picked_paths = _coerce_paths(files)
        if picked_paths:
            existing = {x.resolve() for x in self.target_video_files}
            first_new_idx: Optional[int] = None
            for p in picked_paths:
                if p.is_file() and p.resolve() not in existing:
                    if first_new_idx is None:
                        first_new_idx = len(self.target_video_files)
                    self.target_video_files.append(p)
                    existing.add(p.resolve())
            if first_new_idx is not None:
                self.active_video_idx = first_new_idx
            self._rebuild_video_list()
            self._sync_tab_visibility(do_update=True)

    def _on_clear_target_videos(self, _e=None) -> None:
        self.target_video_files.clear()
        self._video_states.clear()
        self._drop_inactive_preview_buffers(keep_tab="image" if self.active_tab == "image" else "")
        self.active_video_idx = 0
        self.video_workspace_box.visible = False
        self.video_empty_box.visible = True
        self.video_nav_row.visible = False
        self.single_video_name_text.visible = False
        self.video_canvas_actions_row.visible = False
        self.video_clear_btn.visible = False
        self._rebuild_video_list()
        self._sync_tab_visibility(do_update=True)

    def _remove_target_video(self, index: int) -> None:
        if 0 <= index < len(self.target_video_files):
            removed = self.target_video_files.pop(index)
            rem_key = str(removed.resolve())
            self._video_states.pop(rem_key, None)
            if self._active_video_path_key == rem_key:
                self._close_scrub_cap()
                self._active_video_bgr = None
                self._active_video_path_key = ""
                self._active_video_swapped_url = ""
            if self.active_video_idx >= len(self.target_video_files):
                self.active_video_idx = max(0, len(self.target_video_files) - 1)
            self._rebuild_video_list()
            self._sync_tab_visibility(do_update=True)

    def _step_active_video(self, delta: int) -> None:
        if not self.target_video_files:
            return
        self.active_video_idx = (self.active_video_idx + delta) % len(self.target_video_files)
        self._rebuild_video_list()
        self._sync_tab_visibility(do_update=True)

    def _on_active_video_select(self, _e=None) -> None:
        try:
            idx = int(self.active_video_dropdown.value or "0")
        except ValueError:
            idx = 0
        if 0 <= idx < len(self.target_video_files):
            self.active_video_idx = idx
            self._refresh_active_video_workspace(auto_detect=True)
            self._sync_tab_visibility(do_update=True)

    def _read_video_frame_cached(self, path: Path, frame_idx: int) -> tuple[Optional[np.ndarray], int, float, float]:
        """复用当前活动视频的常驻 VideoCapture 句柄快速跳帧（单次仅 2~5ms），切换视频时自动关闭旧句柄防泄漏。"""
        key = str(path.resolve())
        with self._scrub_cap_lock:
            if self._scrub_cap is None or self._scrub_cap_key != key or not self._scrub_cap.isOpened():
                if self._scrub_cap is not None:
                    try:
                        self._scrub_cap.release()
                    except Exception:
                        pass
                cap = cv2.VideoCapture(str(path))
                if not cap.isOpened():
                    try:
                        cap.release()
                    except Exception:
                        pass
                    self._scrub_cap = None
                    self._scrub_cap_key = ""
                    self._scrub_last_pos = -999
                    return None, 0, 25.0, 1.0
                self._scrub_cap = cap
                self._scrub_cap_key = key
                self._scrub_last_pos = -999

            cap = self._scrub_cap
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
            if not np.isfinite(fps) or fps <= 0.1:
                fps = 25.0
            clamped = max(0, min(frame_idx, total - 1)) if total > 0 else max(0, frame_idx)
            if clamped != self._scrub_last_pos + 1:
                cap.set(cv2.CAP_PROP_POS_FRAMES, clamped)
            ok, raw_frame = cap.read()
            if not ok or raw_frame is None:
                self._scrub_last_pos = -999
                return None, total, fps, 1.0
            self._scrub_last_pos = clamped
            small_frame, sc = _downscale_frame_in_place(raw_frame, max_side=960)
            if small_frame is not raw_frame:
                del raw_frame
            return small_frame, total, fps, sc

    def _get_or_init_video_state(self, path: Path) -> _VideoMappingState:
        key = str(path.resolve())
        vst = self._video_states.get(key)
        if vst is None:
            vst = _VideoMappingState()
            self._video_states[key] = vst
        return vst

    def _ensure_active_video_loaded(self, path: Path, vst: _VideoMappingState) -> Optional[np.ndarray]:
        key = str(path.resolve())
        if self._active_video_path_key != key or self._active_video_bgr is None:
            self._active_video_bgr = None
            self._active_video_swapped_url = ""
            vst.showing_swapped_preview = False
            if path.is_file():
                frame, total, fps, sc = self._read_video_frame_cached(path, vst.current_frame_idx)
                self._active_video_bgr = frame
                self._active_video_path_key = key if frame is not None else ""
                if frame is not None:
                    vst.total_frames = max(1, total)
                    vst.fps = fps
                    vst.duration_sec = vst.total_frames / max(0.1, fps)
                    vst.preview_scale = sc
        return self._active_video_bgr

    def _rebuild_video_list(self) -> None:
        rows: List[ft.Control] = []
        dd_opts: List[ft.dropdown.Option] = []
        total = len(self.target_video_files)
        if total > 0:
            self.active_video_idx = max(0, min(self.active_video_idx, total - 1))
        else:
            self.active_video_idx = 0

        for idx, path in enumerate(self.target_video_files):
            size_str = format_file_size(path.stat().st_size) if path.exists() else ""
            vst = self._video_states.get(str(path.resolve()))
            b_cnt = sum(1 for s in vst.roster_slots if s.bound_source is not None) if vst else 0
            tag_suffix = f" [已绑{b_cnt}角色]" if b_cnt > 0 else ""
            dd_opts.append(ft.dropdown.Option(str(idx), f"{idx + 1}/{total} · {path.name}{tag_suffix}"))
            row = SurfaceContainer(
                surface_role="card",
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                ink=True,
                on_click=lambda _e, i=idx: self._select_video_by_index(i),
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.MOVIE_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                        ft.Text(path.name + tag_suffix, size=12, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.Text(size_str, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.IconButton(
                            icon=ft.Icons.CLOSE_ROUNDED,
                            icon_size=15,
                            width=26,
                            height=26,
                            padding=0,
                            tooltip="移除",
                            on_click=lambda _e, i=idx: self._remove_target_video(i),
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            rows.append(row)

        self.video_file_list.set_items(rows)
        self.video_count_text.value = f"已选 {total} 个视频" if total else "未选择目标视频"
        self.active_video_dropdown.options = dd_opts
        if total > 0:
            self.active_video_dropdown.value = str(self.active_video_idx)
            self.single_video_name_text.value = self.target_video_files[self.active_video_idx].name
        self.single_video_name_text.visible = total == 1
        self.video_nav_row.visible = total > 1
        self.video_empty_box.visible = total == 0
        self.video_workspace_box.visible = total > 0
        self.video_canvas_actions_row.visible = total > 0
        self.video_clear_btn.visible = total > 0
        if total > 0 and self.active_tab == "video":
            self._refresh_active_video_workspace(auto_detect=True)

    def _select_video_by_index(self, idx: int) -> None:
        if 0 <= idx < len(self.target_video_files):
            self.active_video_idx = idx
            self.active_video_dropdown.value = str(idx)
            self._refresh_active_video_workspace(auto_detect=True)
            self._sync_tab_visibility(do_update=True)

    def _refresh_active_video_workspace(self, *, auto_detect: bool = False) -> None:
        if not self.target_video_files:
            return
        path = self.target_video_files[self.active_video_idx]
        vst = self._get_or_init_video_state(path)
        bgr = self._ensure_active_video_loaded(path, vst)
        max_f = max(1, vst.total_frames - 1)
        self.video_timeline_slider.min = 0
        self.video_timeline_slider.max = max_f
        self.video_timeline_slider.value = min(max_f, max(0, vst.current_frame_idx))
        cur_sec = vst.current_frame_idx / max(0.1, vst.fps)
        self.video_time_text.value = f"{_format_mmss(cur_sec)} / {_format_mmss(vst.duration_sec)}"
        self._render_video_canvas_and_strip(path, vst)
        if auto_detect and not vst.detected_any and bgr is not None and self._models_downloaded_locally():
            self._schedule_bg_coro(self._detect_current_video_frame_faces(path, silent=True))

    def _on_video_slider_dragging(self, e) -> None:
        """拖动进度条时通过最新帧覆盖后台实时解码推送画面（~28fps 零积压跟手预览）。"""
        if not self.target_video_files or self._processing:
            return
        try:
            self._ui_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        path = self.target_video_files[self.active_video_idx]
        vst = self._get_or_init_video_state(path)
        f_idx = int(round(float(e.control.value or 0)))
        cur_sec = f_idx / max(0.1, vst.fps)
        self.video_time_text.value = f"{_format_mmss(cur_sec)} / {_format_mmss(vst.duration_sec)}"

        # 拖动开始时如果正在显示换脸静态预览或旧帧人脸框，立即隐藏旧人脸框，保持底图就地更新零闪烁
        if vst.showing_swapped_preview:
            vst.showing_swapped_preview = False
            self._render_video_canvas_and_strip(path, vst)
            self.safe_update_controls(self.video_workspace_box)
        else:
            hid_any = False
            for ctrl in self._active_video_box_controls:
                if ctrl.visible:
                    ctrl.visible = False
                    hid_any = True
            if hid_any:
                self.safe_update_controls(self.video_canvas_holder, self.video_time_text)
            else:
                self.safe_update_controls(self.video_time_text)

        self._enqueue_realtime_scrub_frame(f_idx)

    def _enqueue_realtime_scrub_frame(self, frame_idx: int) -> None:
        with self._scrub_req_lock:
            self._scrub_pending_frame = frame_idx
            need_spawn = not self._scrub_worker_alive
            if need_spawn:
                self._scrub_worker_alive = True
        self._scrub_wake.set()
        if need_spawn:
            threading.Thread(target=self._scrub_worker_loop, daemon=True, name="faceswap-scrub").start()

    def _scrub_worker_loop(self) -> None:
        try:
            while not self._disposed and self._attached and not self._processing:
                if not self._scrub_wake.wait(timeout=1.5):
                    with self._scrub_req_lock:
                        if self._scrub_pending_frame is None:
                            return
                self._scrub_wake.clear()
                with self._scrub_req_lock:
                    target_idx = self._scrub_pending_frame
                    self._scrub_pending_frame = None
                files_snap = list(self.target_video_files)
                if target_idx is None or not files_snap or self.active_tab != "video":
                    continue

                now = time.monotonic()
                elapsed = now - self._last_scrub_push_ts
                if elapsed < 0.034:
                    time.sleep(0.034 - elapsed)
                    # 睡眠期间若有更新的拖动位置到达，直接跳到最新位置避免解码过时帧
                    with self._scrub_req_lock:
                        if self._scrub_pending_frame is not None:
                            target_idx = self._scrub_pending_frame
                            self._scrub_pending_frame = None

                if self.active_tab != "video":
                    continue
                files_snap = list(self.target_video_files)
                idx_snap = self.active_video_idx
                if not (0 <= idx_snap < len(files_snap)):
                    continue
                path = files_snap[idx_snap]
                frame, total, fps, sc = self._read_video_frame_cached(path, target_idx)
                if frame is None:
                    continue

                with self._scrub_cap_lock:
                    if self.active_tab != "video":
                        if self._scrub_cap is not None:
                            try:
                                self._scrub_cap.release()
                            except Exception:
                                pass
                            self._scrub_cap = None
                            self._scrub_cap_key = ""
                            self._scrub_last_pos = -999
                        self._active_video_bgr = None
                        continue
                    vst = self._get_or_init_video_state(path)
                    vst.current_frame_idx = max(0, min(target_idx, max(0, total - 1))) if total > 0 else target_idx
                    vst.preview_scale = sc
                    self._active_video_bgr = frame
                    self._active_video_path_key = str(path.resolve())

                url = encode_frame_jpeg_data_url(frame, quality=72, max_side=640)
                if not url:
                    continue
                self._last_scrub_push_ts = time.monotonic()
                loop = self._ui_loop
                if loop is None:
                    continue

                def _apply_drag_url(u: str = url) -> None:
                    if self._disposed or not self._attached or self._processing:
                        return
                    targets: List[ft.Control] = []
                    if self._active_video_base_img is not None:
                        self._active_video_base_img.src = u
                        targets.append(self._active_video_base_img)
                    if self._zoom_dialog_base_img is not None:
                        self._zoom_dialog_base_img.src = u
                        targets.append(self._zoom_dialog_base_img)
                    if targets:
                        self.safe_update_controls(*targets)

                try:
                    loop.call_soon_threadsafe(_apply_drag_url)
                except Exception:
                    pass
        except Exception as exc:
            logger.debug("视频拖动抽帧线程异常退出: %s", exc)
        finally:
            with self._scrub_req_lock:
                self._scrub_worker_alive = False

    def _on_video_slider_seek(self, e) -> None:
        if not self.target_video_files:
            return
        f_idx = int(round(float(e.control.value or 0)))
        self._seek_active_video_to_frame(f_idx)

    def _step_video_time(self, delta_sec: float) -> None:
        if not self.target_video_files:
            return
        path = self.target_video_files[self.active_video_idx]
        vst = self._get_or_init_video_state(path)
        step_frames = max(1, int(round(abs(delta_sec) * vst.fps)))
        if delta_sec < 0:
            step_frames = -step_frames
        new_idx = max(0, min(max(0, vst.total_frames - 1), vst.current_frame_idx + step_frames))
        self._seek_active_video_to_frame(new_idx)

    def _seek_active_video_to_frame(self, frame_idx: int) -> None:
        if not self.target_video_files:
            return
        with self._scrub_req_lock:
            self._scrub_pending_frame = None
        path = self.target_video_files[self.active_video_idx]
        vst = self._get_or_init_video_state(path)
        frame, total, fps, sc = self._read_video_frame_cached(path, frame_idx)
        if frame is None:
            return
        self._active_video_bgr = frame
        self._active_video_path_key = str(path.resolve())
        if total > 0:
            vst.total_frames = total
            vst.duration_sec = total / max(0.1, fps)
        vst.fps = fps
        vst.preview_scale = sc
        vst.current_frame_idx = max(0, min(frame_idx, max(0, vst.total_frames - 1)))
        vst.current_frame_faces = []
        vst.current_frame_slot_indices = []
        vst.showing_swapped_preview = False
        max_f = max(1, vst.total_frames - 1)
        self.video_timeline_slider.max = max_f
        self.video_timeline_slider.value = min(max_f, vst.current_frame_idx)
        cur_sec = vst.current_frame_idx / max(0.1, vst.fps)
        self.video_time_text.value = f"{_format_mmss(cur_sec)} / {_format_mmss(vst.duration_sec)}"
        self._render_video_canvas_and_strip(path, vst)
        self.safe_update_controls(self.video_stage)
        if self._models_downloaded_locally():
            self._schedule_bg_coro(self._detect_current_video_frame_faces(path, silent=True))

    def _merge_discovered_faces_into_video_roster(
        self,
        vst: _VideoMappingState,
        faces: List[DiscoveredTargetFace],
        *,
        sim_thresh: float = 0.40,
    ) -> List[int]:
        mapped_indices: List[int] = []
        for df in faces:
            if df.preview_crop_bgr.shape[0] > 88:
                df.preview_crop_bgr = cv2.resize(df.preview_crop_bgr, (88, 88), interpolation=cv2.INTER_AREA)
            best_idx = -1
            best_sim = sim_thresh
            emb = df.embedding_512.reshape(-1)
            for r_idx, slot in enumerate(vst.roster_slots):
                sim = float(np.dot(emb, slot.target_face.embedding_512.reshape(-1)))
                if sim >= best_sim:
                    best_sim = sim
                    best_idx = r_idx
            if best_idx < 0:
                new_num = len(vst.roster_slots) + 1
                av_url = encode_frame_jpeg_data_url(df.preview_crop_bgr, quality=86, max_side=88) or _TRANSPARENT_1PX_PNG
                new_slot = _TargetSlot(
                    slot_id=f"vid_role_{new_num}_{df.frame_index}",
                    label=f"角色 #{new_num}",
                    target_face=df,
                    avatar_url=av_url,
                    bound_source=None,
                )
                best_idx = len(vst.roster_slots)
                vst.roster_slots.append(new_slot)
            mapped_indices.append(best_idx)
        return mapped_indices

    async def _detect_current_video_frame_faces(self, path: Path, *, silent: bool = False) -> None:
        vst = self._get_or_init_video_state(path)
        bgr = self._ensure_active_video_loaded(path, vst)
        if bgr is None:
            return
        frame_snap = bgr
        f_idx_snap = vst.current_frame_idx
        ts_snap = f_idx_snap / max(0.1, vst.fps)
        try:
            svc = await self._ensure_models_downloaded_and_loaded()
            discovered = await asyncio.to_thread(
                svc.discover_image_faces,
                frame_snap,
                det_thresh=0.45,
                frame_index=f_idx_snap,
                timestamp_sec=ts_snap,
            )
            if vst.current_frame_idx != f_idx_snap:
                return
            vst.current_frame_faces = discovered
            vst.current_frame_slot_indices = self._merge_discovered_faces_into_video_roster(vst, discovered)
            vst.detected_any = True
            vst.showing_swapped_preview = False
            if self.target_video_files and self.target_video_files[self.active_video_idx].resolve() == path.resolve():
                self._render_video_canvas_and_strip(path, vst)
                self._sync_tab_visibility(do_update=True)
            if not silent:
                self.progress_text.value = (
                    f"{path.name} ({_format_mmss(ts_snap)}) · 当前帧 {len(discovered)} 人，全片累计 {len(vst.roster_slots)} 个角色"
                )
                self.safe_update_controls(self.footer_bar)
        except InterruptedError:
            pass
        except Exception as exc:
            if not silent:
                self._show_toast(f"视频帧人脸检测失败：{exc}")
        finally:
            if not self._processing:
                self.progress_bar.visible = False
                self.safe_update_controls(self.footer_bar)

    async def _on_scan_video_all_roles(self, _e=None) -> None:
        if not self.target_video_files:
            self._show_toast("请先选择一个目标视频")
            return
        path = self.target_video_files[self.active_video_idx]
        vst = self._get_or_init_video_state(path)
        self.progress_bar.visible = True
        self.progress_bar.value = None
        self.progress_text.value = f"正在跨时间轴扫描《{path.name}》的全部出场人物…"
        self.safe_update_controls(self.footer_bar)
        try:
            svc = await self._ensure_models_downloaded_and_loaded()
            roles = await asyncio.to_thread(
                svc.scan_video_unique_faces,
                path,
                max_samples=14,
                merge_sim_threshold=0.40,
                det_thresh=0.48,
            )
            prev_slots = list(vst.roster_slots)
            new_roster: List[_TargetSlot] = []
            for idx, rf in enumerate(roles, 1):
                if rf.preview_crop_bgr.shape[0] > 88:
                    rf.preview_crop_bgr = cv2.resize(rf.preview_crop_bgr, (88, 88), interpolation=cv2.INTER_AREA)
                av_url = encode_frame_jpeg_data_url(rf.preview_crop_bgr, quality=86, max_side=88) or _TRANSPARENT_1PX_PNG
                matched_bound: Optional[_BoundSourceChoice] = None
                for old in prev_slots:
                    if old.bound_source is not None:
                        sim = float(np.dot(old.target_face.embedding_512.reshape(-1), rf.embedding_512.reshape(-1)))
                        if sim >= 0.40:
                            matched_bound = old.bound_source
                            break
                new_roster.append(
                    _TargetSlot(
                        slot_id=f"vid_role_{idx}_{rf.frame_index}",
                        label=f"角色 #{idx}",
                        target_face=rf,
                        avatar_url=av_url,
                        bound_source=matched_bound,
                    )
                )
            for old in prev_slots:
                if old.bound_source is not None:
                    already = any(
                        float(np.dot(old.target_face.embedding_512.reshape(-1), ns.target_face.embedding_512.reshape(-1))) >= 0.40
                        for ns in new_roster
                    )
                    if not already:
                        old.label = f"角色 #{len(new_roster) + 1}"
                        new_roster.append(old)

            vst.roster_slots = new_roster
            vst.scanned_full = True
            vst.detected_any = True
            if vst.current_frame_faces:
                vst.current_frame_slot_indices = self._merge_discovered_faces_into_video_roster(vst, vst.current_frame_faces)
            else:
                await self._detect_current_video_frame_faces(path, silent=True)
            self._render_video_canvas_and_strip(path, vst)
            self.progress_text.value = f"扫描完成：《{path.name}》共识别出 {len(vst.roster_slots)} 位不同出场人物"
            self._show_toast(f"已识别 {len(vst.roster_slots)} 位出场人物，点击角色或画面人脸框即可分别绑定源脸")
        except InterruptedError:
            pass
        except Exception as exc:
            self._show_toast(f"扫描视频人物失败：{exc}")
        finally:
            self.progress_bar.visible = False
            self._sync_tab_visibility(do_update=True)

    def _render_video_canvas_and_strip(self, path: Path, vst: _VideoMappingState) -> None:
        bgr = self._ensure_active_video_loaded(path, vst)
        if bgr is None:
            self.video_canvas_holder.content = ft.Text(f"无法读取视频画面：{path.name}", size=12, color=ft.Colors.ERROR)
            self.video_mapping_cards_row.controls = []
            return

        max_w, max_h = self._compute_canvas_max_wh("video")
        bound_cnt = sum(1 for s in vst.roster_slots if s.bound_source is not None)

        if vst.showing_swapped_preview and self._active_video_swapped_url:
            orig_h, orig_w = bgr.shape[:2]
            sc = min(float(max_w) / max(1.0, orig_w), float(max_h) / max(1.0, orig_h))
            dw, dh = max(80, int(round(orig_w * sc))), max(64, int(round(orig_h * sc)))
            self._active_video_base_img = None
            self._active_video_box_controls = []
            self.video_canvas_holder.content = ft.Image(
                src=self._active_video_swapped_url,
                width=dw,
                height=dh,
                fit=ft.BoxFit.FILL,
                gapless_playback=True,
                border_radius=ft.BorderRadius.all(6),
            )
            self.video_preview_label.value = "效果预览"
            self.video_preview_swap_btn.content = "返回选脸"
            self.video_preview_swap_btn.icon = ft.Icons.TAG_FACES_ROUNDED
        else:
            entries: List[tuple[np.ndarray, int, _TargetSlot]] = []
            for df, s_idx in zip(vst.current_frame_faces, vst.current_frame_slot_indices):
                if 0 <= s_idx < len(vst.roster_slots):
                    entries.append((df.bbox, s_idx, vst.roster_slots[s_idx]))
            self.video_canvas_holder.content = self._build_interactive_face_stack(
                bgr,
                entries,
                "video",
                max_w=max_w,
                max_h=max_h,
                record_video_refs=True,
            )
            self.video_preview_swap_btn.content = "预览当前帧"
            self.video_preview_swap_btn.icon = ft.Icons.AUTO_FIX_HIGH_ROUNDED
            if vst.detected_any:
                self.video_preview_label.value = (
                    f"{len(vst.roster_slots)} 角色 · 已绑 {bound_cnt}"
                    if bound_cnt > 0
                    else f"当前帧 {len(entries)} 人 · 共 {len(vst.roster_slots)} 角色"
                )
            else:
                self.video_preview_label.value = "拖动时间轴或扫描人物"

        cards: List[ft.Control] = []
        if not vst.roster_slots:
            cards.append(
                ft.Text(
                    "拖动进度条到有人物画面或点上方「扫描全片人物」，即可点选绑定源脸",
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )
            )
        else:
            for i, s in enumerate(vst.roster_slots):
                cards.append(
                    self._build_slot_mapping_card(
                        "video",
                        i,
                        s,
                        on_avatar_seek=lambda f_i=s.target_face.frame_index: self._seek_active_video_to_frame(f_i),
                    )
                )

        self.video_mapping_cards_row.controls = cards
        self.video_clear_map_btn.visible = bound_cnt > 0
        self.video_sync_batch_btn.visible = bound_cnt > 0 and len(self.target_video_files) > 1
        if callable(self._zoom_dialog_refresh_cb) and self.active_tab == "video":
            self._zoom_dialog_refresh_cb()

    # ---- 小窗友好的「放大选脸」大图交互弹窗 ----

    def _open_zoom_mapping_dialog(self, mode: str) -> None:
        if mode == "video":
            if not self.target_video_files:
                return
            file_name = self.target_video_files[self.active_video_idx].name
        else:
            if not self.target_image_files:
                return
            file_name = self.target_image_files[self.active_image_idx].name

        win = getattr(self._page, "window", None)
        win_w = float(getattr(self._page, "width", None) or getattr(win, "width", None) or 1120)
        win_h = float(getattr(self._page, "height", None) or getattr(win, "height", None) or 760)
        dlg_w = int(max(520, min(920, win_w - 80)))
        dlg_h = int(max(360, min(620, win_h - 150)))
        canvas_max_w = max(360, dlg_w - 36)
        canvas_max_h = max(220, dlg_h - (128 if mode == "video" else 88))

        zoom_canvas_holder = ft.Container(alignment=ft.Alignment.CENTER, expand=True)
        zoom_cards_row = ft.Row(spacing=6, scroll=ft.ScrollMode.AUTO, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        zoom_time_txt = ft.Text("00:00.0", size=11, color="#C9D1D9", no_wrap=True)
        zoom_slider = ft.Slider(min=0, max=100, value=0, expand=True)

        def _refresh_zoom() -> None:
            if mode == "video" and self.target_video_files:
                vp = self.target_video_files[self.active_video_idx]
                vst = self._get_or_init_video_state(vp)
                bgr = self._ensure_active_video_loaded(vp, vst)
                if bgr is not None:
                    entries = [
                        (df.bbox, si, vst.roster_slots[si])
                        for df, si in zip(vst.current_frame_faces, vst.current_frame_slot_indices)
                        if 0 <= si < len(vst.roster_slots)
                    ]
                    stk = self._build_interactive_face_stack(
                        bgr,
                        entries,
                        "video",
                        max_w=canvas_max_w,
                        max_h=canvas_max_h,
                        on_after_slot_click=_refresh_zoom,
                    )
                    if isinstance(stk, ft.Stack) and stk.controls and isinstance(stk.controls[0], ft.Image):
                        self._zoom_dialog_base_img = stk.controls[0]
                    zoom_canvas_holder.content = stk
                max_f = max(1, vst.total_frames - 1)
                zoom_slider.max = max_f
                zoom_slider.value = min(max_f, vst.current_frame_idx)
                zoom_time_txt.value = f"{_format_mmss(vst.current_frame_idx / max(0.1, vst.fps))} / {_format_mmss(vst.duration_sec)}"
                zoom_cards_row.controls = [
                    self._build_slot_mapping_card(
                        "video",
                        i,
                        s,
                        on_avatar_seek=lambda f_i=s.target_face.frame_index: (
                            self._seek_active_video_to_frame(f_i),
                            _refresh_zoom(),
                        ),
                        on_after_change=_refresh_zoom,
                    )
                    for i, s in enumerate(vst.roster_slots)
                ] or [ft.Text("拖动进度条或点「扫描全片人物」后直接点击人脸框绑定", size=11, color=ft.Colors.ON_SURFACE_VARIANT)]
            elif mode == "image" and self.target_image_files:
                ip = self.target_image_files[self.active_image_idx]
                ist = self._get_or_init_image_state(ip)
                bgr = self._ensure_active_image_loaded(ip, ist)
                if bgr is not None:
                    entries = [(s.target_face.bbox, i, s) for i, s in enumerate(ist.slots)]
                    zoom_canvas_holder.content = self._build_interactive_face_stack(
                        bgr,
                        entries,
                        "image",
                        max_w=canvas_max_w,
                        max_h=canvas_max_h,
                        on_after_slot_click=_refresh_zoom,
                    )
                zoom_cards_row.controls = [
                    self._build_slot_mapping_card("image", i, s, on_after_change=_refresh_zoom)
                    for i, s in enumerate(ist.slots)
                ] or [ft.Text("未检测到清晰人脸", size=11, color=ft.Colors.ON_SURFACE_VARIANT)]
            self.safe_update_controls(zoom_canvas_holder, zoom_cards_row, zoom_time_txt, zoom_slider)

        def _on_zoom_drag(e) -> None:
            if not self.target_video_files:
                return
            vp = self.target_video_files[self.active_video_idx]
            vst = self._get_or_init_video_state(vp)
            f_idx = int(round(float(e.control.value or 0)))
            zoom_time_txt.value = f"{_format_mmss(f_idx / max(0.1, vst.fps))} / {_format_mmss(vst.duration_sec)}"
            self.video_timeline_slider.value = f_idx
            self.video_time_text.value = zoom_time_txt.value
            self.safe_update_controls(zoom_time_txt, self.video_time_text)
            self._enqueue_realtime_scrub_frame(f_idx)

        def _on_zoom_seek(e) -> None:
            f_idx = int(round(float(e.control.value or 0)))
            self._seek_active_video_to_frame(f_idx)
            _refresh_zoom()

        zoom_slider.on_change = _on_zoom_drag
        zoom_slider.on_change_end = _on_zoom_seek

        dlg: Optional[ft.AlertDialog] = None

        def _close_zoom(_e=None) -> None:
            self._zoom_dialog_refresh_cb = None
            self._zoom_dialog_base_img = None
            close_dialog(self._page, dlg)

        self._zoom_dialog_refresh_cb = _refresh_zoom
        _refresh_zoom()

        stage_children: List[ft.Control] = [
            SurfaceContainer(
                surface_role="panel",
                expand=True,
                bgcolor="#0E1117",
                border_radius=8,
                padding=6,
                clip_behavior=ft.ClipBehavior.HARD_EDGE,
                alignment=ft.Alignment.CENTER,
                content=zoom_canvas_holder,
            )
        ]
        if mode == "video":
            stage_children.append(
                ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.SCHEDULE_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                        zoom_time_txt,
                        zoom_slider,
                        ft.TextButton("扫描全片人物", icon=ft.Icons.TRAVEL_EXPLORE_ROUNDED, on_click=self._on_scan_video_all_roles),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
        stage_children.append(
            SurfaceContainer(
                surface_role="card",
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                content=ft.Row(
                    controls=[
                        ft.Text("点击人脸框绑定:", size=11.5, weight=ft.FontWeight.W_600, no_wrap=True),
                        ft.Container(content=zoom_cards_row, expand=True),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )

        dlg = workspace_dialog(
            self._page,
            title=f"大图精准选脸映射 · {file_name}",
            icon=ft.Icons.OPEN_IN_FULL_ROUNDED,
            width=dlg_w,
            height=dlg_h,
            content=ft.Column(controls=stage_children, spacing=6, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            actions=[ft.FilledButton("完成", icon=ft.Icons.CHECK_ROUNDED, on_click=_close_zoom)],
            on_close=_close_zoom,
        )
        self._page.show_dialog(dlg)

    # ---- 点选目标人物绑定源脸（支持复用已有源脸、本地选新源脸及多人源图选脸） ----

    async def _on_target_slot_click(
        self,
        mode: str,
        slot_idx: int,
        *,
        on_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        slot = self._get_active_slot(mode, slot_idx)
        if slot is None:
            return

        if self.source_path is not None and self.source_path.is_file() and self._cached_source_profile is None:
            if self._models_downloaded_locally():
                try:
                    svc = await self._ensure_models_downloaded_and_loaded()
                    await self._resolve_source_profile(svc)
                except Exception:
                    pass

        if not self._source_pool and slot.bound_source is None:
            await self._pick_and_bind_local_source_for_slot(mode, slot_idx, on_changed=on_changed)
            return

        self._open_slot_source_chooser_dialog(mode, slot_idx, slot, on_changed=on_changed)

    def _get_active_slot(self, mode: str, slot_idx: int) -> Optional[_TargetSlot]:
        if mode == "video":
            if not self.target_video_files:
                return None
            vst = self._video_states.get(str(self.target_video_files[self.active_video_idx].resolve()))
            if vst and 0 <= slot_idx < len(vst.roster_slots):
                return vst.roster_slots[slot_idx]
            return None
        if not self.target_image_files:
            return None
        ist = self._image_states.get(str(self.target_image_files[self.active_image_idx].resolve()))
        if ist and 0 <= slot_idx < len(ist.slots):
            return ist.slots[slot_idx]
        return None

    def _apply_bound_choice_to_slot(self, mode: str, slot_idx: int, choice: Optional[_BoundSourceChoice]) -> None:
        slot = self._get_active_slot(mode, slot_idx)
        if slot is None:
            return
        slot.bound_source = choice
        if mode == "video" and self.target_video_files:
            vp = self.target_video_files[self.active_video_idx]
            vst = self._get_or_init_video_state(vp)
            vst.showing_swapped_preview = False
            self._rebuild_video_list()
        elif mode == "image" and self.target_image_files:
            ip = self.target_image_files[self.active_image_idx]
            ist = self._get_or_init_image_state(ip)
            ist.showing_swapped_preview = False
            self._rebuild_image_list()
        self._sync_tab_visibility(do_update=True)

    def _unbind_slot(self, mode: str, slot_idx: int) -> None:
        self._apply_bound_choice_to_slot(mode, slot_idx, None)

    def _clear_current_file_mappings(self, mode: str) -> None:
        if mode == "video" and self.target_video_files:
            vp = self.target_video_files[self.active_video_idx]
            vst = self._video_states.get(str(vp.resolve()))
            if vst:
                for s in vst.roster_slots:
                    s.bound_source = None
                vst.showing_swapped_preview = False
            self._rebuild_video_list()
        elif mode == "image" and self.target_image_files:
            ip = self.target_image_files[self.active_image_idx]
            ist = self._image_states.get(str(ip.resolve()))
            if ist:
                for s in ist.slots:
                    s.bound_source = None
                ist.showing_swapped_preview = False
            self._rebuild_image_list()
        self._sync_tab_visibility(do_update=True)

    def _open_slot_source_chooser_dialog(
        self,
        mode: str,
        slot_idx: int,
        slot: _TargetSlot,
        *,
        on_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        dlg: Optional[ft.AlertDialog] = None

        def _close(_e=None) -> None:
            close_dialog(self._page, dlg)

        def _choose_existing(ch: _BoundSourceChoice) -> None:
            _close()
            self._apply_bound_choice_to_slot(mode, slot_idx, ch)
            if callable(on_changed):
                on_changed()
            self._show_toast(f"已设置对应关系：{slot.label} → {ch.label}")

        async def _pick_new(_e=None) -> None:
            _close()
            await self._pick_and_bind_local_source_for_slot(mode, slot_idx, on_changed=on_changed)

        def _clear_binding(_e=None) -> None:
            _close()
            self._unbind_slot(mode, slot_idx)
            if callable(on_changed):
                on_changed()

        pool_items: List[ft.Control] = []
        for ch in self._source_pool:
            is_cur = slot.bound_source is not None and slot.bound_source.choice_id == ch.choice_id
            is_top = self.source_path is not None and ch.path is not None and ch.path.resolve() == self.source_path.resolve()
            sub_tag = "当前默认源脸 · 点击套用" if is_top else "本会话已加载源脸 · 点击复用"
            if is_cur:
                sub_tag = "当前已绑定该源脸"
            pool_items.append(
                SurfaceContainer(
                    surface_role="card",
                    ink=True,
                    on_click=lambda _e, c=ch: _choose_existing(c),
                    bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.GREEN) if is_cur else ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1.5 if is_cur else 1, ft.Colors.GREEN if is_cur else ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                    content=ft.Row(
                        controls=[
                            ft.Image(
                                src=ch.avatar_url or _TRANSPARENT_1PX_PNG,
                                width=40,
                                height=40,
                                fit=ft.BoxFit.COVER,
                                border_radius=ft.BorderRadius.all(6),
                            ),
                            ft.Column(
                                [
                                    ft.Text(ch.label, size=12.5, weight=ft.FontWeight.W_600),
                                    ft.Text(sub_tag, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                                tight=True,
                            ),
                            ft.Icon(
                                ft.Icons.CHECK_CIRCLE_ROUNDED if is_cur else ft.Icons.ADD_CIRCLE_OUTLINE_ROUNDED,
                                size=18,
                                color=ft.Colors.GREEN if is_cur else ft.Colors.PRIMARY,
                            ),
                        ],
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        header_row = ft.Row(
            controls=[
                ft.Image(
                    src=slot.avatar_url or _TRANSPARENT_1PX_PNG,
                    width=48,
                    height=48,
                    fit=ft.BoxFit.COVER,
                    border_radius=ft.BorderRadius.all(8),
                ),
                ft.Column(
                    [
                        ft.Text(f"目标人物：{slot.label}", size=13, weight=ft.FontWeight.W_600),
                        ft.Text("可直接套用下方已有源脸，或从本地选择一张新的源脸照片（支持多人源图选脸）", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=2,
                    expand=True,
                    tight=True,
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        body_controls: List[ft.Control] = [header_row]
        if pool_items:
            body_controls.append(
                ft.Container(
                    height=min(210, max(64, len(pool_items) * 60)),
                    content=ft.Column(controls=pool_items, spacing=6, scroll=ft.ScrollMode.AUTO),
                )
            )

        actions: List[ft.Control] = [ft.TextButton("关闭", on_click=_close)]
        if slot.bound_source is not None:
            actions.append(ft.OutlinedButton("恢复原脸（不替换）", icon=ft.Icons.PERSON_OFF_OUTLINED, on_click=_clear_binding))
        actions.append(
            ft.FilledButton("选择新源脸照片…", icon=ft.Icons.ADD_PHOTO_ALTERNATE_ROUNDED, on_click=_pick_new)
        )

        dlg = workspace_dialog(
            self._page,
            title=f"设置换脸对应关系 · {slot.label}",
            icon=ft.Icons.HOW_TO_REG_ROUNDED,
            width=480,
            content=ft.Column(controls=body_controls, spacing=10, tight=True),
            actions=actions,
            on_close=_close,
        )
        self._page.show_dialog(dlg)

    async def _pick_and_bind_local_source_for_slot(
        self,
        mode: str,
        slot_idx: int,
        *,
        on_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        slot = self._get_active_slot(mode, slot_idx)
        if slot is None:
            return
        files = await pick_files(
            self._page,
            dialog_title=f"为 {slot.label} 选择要替换成的源人脸照片",
            allowed_extensions=["jpg", "jpeg", "jfif", "png", "webp", "bmp"],
            allow_multiple=False,
        )
        picked = _coerce_paths(files)
        if not picked:
            return
        src_img_path = picked[0]
        try:
            svc = await self._ensure_models_downloaded_and_loaded()
            bgr, _, _, _ = await asyncio.to_thread(_read_image_preview_capped, src_img_path, 1280)
            if bgr is None:
                self._show_toast(f"无法读取图片：{src_img_path.name}")
                return
            profiles = await asyncio.to_thread(svc.extract_all_source_faces, bgr)
            del bgr
        except InterruptedError:
            return
        except Exception as exc:
            self._show_toast(f"源人脸提取失败：{exc}")
            return
        finally:
            if not self._processing:
                self.progress_bar.visible = False
                self.safe_update_controls(self.footer_bar)

        if len(profiles) == 1:
            prof = profiles[0]
            av_url = encode_frame_jpeg_data_url(prof.preview_crop_bgr, quality=88, max_side=88) or _TRANSPARENT_1PX_PNG
            choice = self._register_source_choice(
                label=src_img_path.stem,
                path=src_img_path,
                profile=prof,
                avatar_url=av_url,
            )
            self._apply_bound_choice_to_slot(mode, slot_idx, choice)
            if callable(on_changed):
                on_changed()
            self._show_toast(f"已绑定：{slot.label} → {choice.label}")
            return

        self._open_multi_face_source_picker_dialog(mode, slot_idx, slot, src_img_path, profiles, on_changed=on_changed)

    def _open_multi_face_source_picker_dialog(
        self,
        mode: str,
        slot_idx: int,
        slot: _TargetSlot,
        src_img_path: Path,
        profiles: List[SourceFaceProfile],
        *,
        on_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        dlg: Optional[ft.AlertDialog] = None

        def _close(_e=None) -> None:
            close_dialog(self._page, dlg)

        def _pick_idx(p_idx: int, prof: SourceFaceProfile, av_url: str) -> None:
            _close()
            choice = self._register_source_choice(
                label=f"{src_img_path.stem}(#{p_idx + 1})",
                path=src_img_path,
                profile=prof,
                avatar_url=av_url,
            )
            self._apply_bound_choice_to_slot(mode, slot_idx, choice)
            if callable(on_changed):
                on_changed()
            self._show_toast(f"已绑定：{slot.label} → {choice.label}")

        face_tiles: List[ft.Control] = []
        for idx, prof in enumerate(profiles):
            av_url = encode_frame_jpeg_data_url(prof.preview_crop_bgr, quality=88, max_side=88) or _TRANSPARENT_1PX_PNG
            face_tiles.append(
                SurfaceContainer(
                    surface_role="card",
                    ink=True,
                    on_click=lambda _e, i=idx, pr=prof, u=av_url: _pick_idx(i, pr, u),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                    padding=8,
                    width=104,
                    content=ft.Column(
                        [
                            ft.Image(
                                src=av_url,
                                width=84,
                                height=84,
                                fit=ft.BoxFit.COVER,
                                border_radius=ft.BorderRadius.all(8),
                            ),
                            ft.Text(f"源图 #{idx + 1}", size=12, weight=ft.FontWeight.W_600),
                        ],
                        spacing=5,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        dlg = workspace_dialog(
            self._page,
            title=f"源图含多张人脸 · 请选择赋给 {slot.label} 的人脸",
            icon=ft.Icons.GROUPS_ROUNDED,
            width=480,
            content=ft.Column(
                controls=[
                    ft.Text(
                        f"在《{src_img_path.name}》中识别到 {len(profiles)} 张人脸（左起排列），点击即可绑定：",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Row(controls=face_tiles, spacing=10, run_spacing=10, wrap=True),
                ],
                spacing=10,
                tight=True,
            ),
            actions=[ft.TextButton("取消", on_click=_close)],
            on_close=_close,
        )
        self._page.show_dialog(dlg)

    # ---- 批量同步映射与即时单帧换脸效果预览 ----

    def _on_sync_image_mappings_to_all(self, _e=None) -> None:
        if not self.target_image_files:
            return
        cur_p = self.target_image_files[self.active_image_idx]
        cur_st = self._image_states.get(str(cur_p.resolve()))
        if not cur_st:
            return
        bound_templates = [s for s in cur_st.slots if s.bound_source is not None]
        if not bound_templates:
            return
        applied_files = 0
        for p in self.target_image_files:
            if p.resolve() == cur_p.resolve():
                continue
            st = self._get_or_init_image_state(p)
            if st.slots:
                for sl in st.slots:
                    best_b = None
                    best_sim = 0.36
                    for tmpl in bound_templates:
                        sim = float(np.dot(sl.target_face.embedding_512.reshape(-1), tmpl.target_face.embedding_512.reshape(-1)))
                        if sim >= best_sim:
                            best_sim = sim
                            best_b = tmpl.bound_source
                    if best_b is not None:
                        sl.bound_source = best_b
            else:
                st.slots = [
                    _TargetSlot(
                        slot_id=f"sync_{i}",
                        label=t.label,
                        target_face=DiscoveredTargetFace(
                            face_id=t.target_face.face_id,
                            label=t.label,
                            embedding_512=t.target_face.embedding_512.copy(),
                            preview_crop_bgr=t.target_face.preview_crop_bgr,
                            bbox=np.array([-1000.0, -1000.0, -999.0, -999.0], dtype=np.float32),
                            kps=t.target_face.kps.copy(),
                            score=t.target_face.score,
                        ),
                        avatar_url=t.avatar_url,
                        orig_bbox=None,
                        bound_source=t.bound_source,
                    )
                    for i, t in enumerate(bound_templates, 1)
                ]
            applied_files += 1
        self._rebuild_image_list()
        self._sync_tab_visibility(do_update=True)
        self._show_toast(f"已将 {len(bound_templates)} 组人物对应关系按面部身份同步到其余 {applied_files} 张图片")

    def _on_sync_video_mappings_to_all(self, _e=None) -> None:
        if not self.target_video_files:
            return
        cur_v = self.target_video_files[self.active_video_idx]
        cur_vst = self._video_states.get(str(cur_v.resolve()))
        if not cur_vst:
            return
        bound_templates = [s for s in cur_vst.roster_slots if s.bound_source is not None]
        if not bound_templates:
            return
        applied = 0
        for vp in self.target_video_files:
            if vp.resolve() == cur_v.resolve():
                continue
            vst = self._get_or_init_video_state(vp)
            for tmpl in bound_templates:
                matched = False
                for sl in vst.roster_slots:
                    sim = float(np.dot(sl.target_face.embedding_512.reshape(-1), tmpl.target_face.embedding_512.reshape(-1)))
                    if sim >= 0.38:
                        sl.bound_source = tmpl.bound_source
                        matched = True
                        break
                if not matched:
                    vst.roster_slots.append(
                        _TargetSlot(
                            slot_id=f"vsync_{len(vst.roster_slots) + 1}",
                            label=f"角色 #{len(vst.roster_slots) + 1}",
                            target_face=tmpl.target_face,
                            avatar_url=tmpl.avatar_url,
                            bound_source=tmpl.bound_source,
                        )
                    )
            applied += 1
        self._rebuild_video_list()
        self._sync_tab_visibility(do_update=True)
        self._show_toast(f"已将 {len(bound_templates)} 个角色对应关系同步到其余 {applied} 个视频")

    def _build_rules_for_slots(
        self,
        svc: FaceSwapService,
        slots: List[_TargetSlot],
        *,
        include_bbox: bool,
        use_orig_bbox: bool = True,
    ) -> List[FaceMappingRule]:
        rules: List[FaceMappingRule] = []
        for s in slots:
            if s.bound_source is None:
                continue
            reproj_src = svc.reproject_source_profile(s.bound_source.profile)
            bbox_anchor = None
            if include_bbox:
                cand_box = s.orig_bbox if (use_orig_bbox and s.orig_bbox is not None) else s.target_face.bbox
                if cand_box is not None and float(cand_box[2]) > 0:
                    bbox_anchor = cand_box.copy()
            rules.append(
                FaceMappingRule(
                    target_embedding_512=s.target_face.embedding_512.copy(),
                    source=reproj_src,
                    target_bbox=bbox_anchor,
                    similarity_threshold=0.28,
                    label=s.label,
                )
            )
        return rules

    async def _on_toggle_image_swap_preview(self, _e=None) -> None:
        if not self.target_image_files:
            return
        path = self.target_image_files[self.active_image_idx]
        st = self._get_or_init_image_state(path)
        if st.showing_swapped_preview:
            st.showing_swapped_preview = False
            self._active_image_swapped_url = ""
            self._render_image_canvas_and_strip(path, st)
            self.safe_update_controls(self.image_stage)
            return
        bgr = self._ensure_active_image_loaded(path, st)
        if bgr is None:
            return
        try:
            svc = await self._ensure_models_downloaded_and_loaded()
            # 预览在降采样预览帧 (<=1280px) 上执行，使用预览空间 bbox 锚点既快又省内存
            rules = self._build_rules_for_slots(svc, st.slots, include_bbox=True, use_orig_bbox=False)
            src_prof: Optional[SourceFaceProfile] = None
            if not rules:
                if self.source_path is None:
                    self._show_toast("请先点击画面人脸框绑定源脸，或在右侧选择默认源脸")
                    return
                src_prof = await self._resolve_source_profile(svc)
            ref_emb = await self._resolve_target_ref_embedding(svc) if not rules else None
            swapped = await asyncio.to_thread(
                svc.swap_frame,
                bgr,
                src_prof,
                face_mappings=rules or None,
                target_mode=self.target_mode_dropdown.value or "largest",
                target_index=int(self.target_index_dropdown.value or "0"),
                target_ref_emb=ref_emb,
                keep_mouth=bool(self.keep_mouth_switch.value),
                enhance_face=bool(self.enhance_switch.value),
                enhance_weight=float(self.enhance_weight_slider.value or 0.75),
                color_correction=float(self.color_corr_slider.value or 0.45),
                ai_watermark=bool(self.watermark_switch.value),
            )
            self._active_image_swapped_url = encode_frame_jpeg_data_url(swapped, quality=88, max_side=1080) or ""
            del swapped
            st.showing_swapped_preview = bool(self._active_image_swapped_url)
            self._render_image_canvas_and_strip(path, st)
            self.safe_update_controls(self.image_stage)
        except InterruptedError:
            pass
        except Exception as exc:
            self._show_toast(f"预览失败：{exc}")
        finally:
            if not self._processing:
                self.progress_bar.visible = False
                self.safe_update_controls(self.footer_bar)

    async def _on_toggle_video_swap_preview(self, _e=None) -> None:
        if not self.target_video_files:
            return
        path = self.target_video_files[self.active_video_idx]
        vst = self._get_or_init_video_state(path)
        if vst.showing_swapped_preview:
            vst.showing_swapped_preview = False
            self._active_video_swapped_url = ""
            self._render_video_canvas_and_strip(path, vst)
            self.safe_update_controls(self.video_stage)
            return
        bgr = self._ensure_active_video_loaded(path, vst)
        if bgr is None:
            return
        try:
            svc = await self._ensure_models_downloaded_and_loaded()
            rules = self._build_rules_for_slots(svc, vst.roster_slots, include_bbox=False)
            src_prof: Optional[SourceFaceProfile] = None
            if not rules:
                if self.source_path is None:
                    self._show_toast("请先点击视频画面人脸框绑定源脸，或在右侧选择默认源脸")
                    return
                src_prof = await self._resolve_source_profile(svc)
            ref_emb = await self._resolve_target_ref_embedding(svc) if not rules else None
            swapped = await asyncio.to_thread(
                svc.swap_frame,
                bgr,
                src_prof,
                face_mappings=rules or None,
                target_mode=self.target_mode_dropdown.value or "largest",
                target_index=int(self.target_index_dropdown.value or "0"),
                target_ref_emb=ref_emb,
                keep_mouth=bool(self.keep_mouth_switch.value),
                enhance_face=bool(self.enhance_switch.value),
                enhance_weight=float(self.enhance_weight_slider.value or 0.75),
                color_correction=float(self.color_corr_slider.value or 0.45),
                ai_watermark=bool(self.watermark_switch.value),
            )
            self._active_video_swapped_url = encode_frame_jpeg_data_url(swapped, quality=88, max_side=960) or ""
            del swapped
            vst.showing_swapped_preview = bool(self._active_video_swapped_url)
            self._render_video_canvas_and_strip(path, vst)
            self.safe_update_controls(self.video_stage)
        except InterruptedError:
            pass
        except Exception as exc:
            self._show_toast(f"预览当前帧失败：{exc}")
        finally:
            if not self._processing:
                self.progress_bar.visible = False
                self.safe_update_controls(self.footer_bar)

    def _preview_single_image_file(self, path: Path, caption: str) -> None:
        for i, p in enumerate(self.target_image_files):
            if p.resolve() == path.resolve():
                self._select_image_by_index(i)
                return

    def _show_selected_original_preview(self) -> None:
        if self.target_image_files:
            st = self._get_or_init_image_state(self.target_image_files[self.active_image_idx])
            st.showing_swapped_preview = False
            self._refresh_active_image_workspace(auto_detect=False)
            self.safe_update_controls(self.image_stage)

    def _hide_image_preview(self, _e=None) -> None:
        self._show_selected_original_preview()

    def _hide_video_preview(self, _e=None) -> None:
        self.video_live_preview_img.visible = False
        self.video_canvas_holder.visible = True
        self.safe_update_controls(self.video_stage)

    async def _on_preview_face_numbers(self, _e=None) -> None:
        """识别当前活动图片或当前视频画面帧中的全部人脸并刷新可点击映射框。"""
        if self.active_tab == "video":
            if not self.target_video_files:
                self._show_toast("请先选择一个目标视频")
                return
            await self._detect_current_video_frame_faces(self.target_video_files[self.active_video_idx], silent=False)
        else:
            if not self.target_image_files:
                self._show_toast("请先选择一张目标图片")
                return
            await self._detect_active_image_faces(self.target_image_files[self.active_image_idx], silent=False)

    def _on_model_dropdown_change(self, _e=None) -> None:
        key = self.model_dropdown.value or DEFAULT_FACE_SWAP_MODEL_KEY
        self.config_service.set_config_value("face_swap_model_key", key)
        if key == "inswapper_128_gfpgan" and self.active_tab != "live":
            self.enhance_switch.value = True
            self.enhance_weight_box.visible = True
        elif key != "inswapper_128_gfpgan":
            self.enhance_switch.value = False
            self.enhance_weight_box.visible = False
        self._refresh_model_badge(do_update=True)
        self.safe_update_controls(self.right_panel)

    def _on_enhance_switch_change(self, _e=None) -> None:
        enabled = bool(self.enhance_switch.value)
        if self.active_tab == "live":
            self._user_toggled_live_enhance = True
            if enabled:
                self._show_toast("提示：GFPGAN 512×512 为重型高清超分模型，实时摄像头建议关闭以保持高帧率")
        else:
            self._user_toggled_offline_enhance = True
        self.enhance_weight_box.visible = enabled
        if enabled and self.model_dropdown.value == "inswapper_128_fp16":
            self.model_dropdown.value = "inswapper_128_gfpgan"
            self.config_service.set_config_value("face_swap_model_key", "inswapper_128_gfpgan")
            self._refresh_model_badge(do_update=False)
        if enabled and self.swap_service is not None and not self.swap_service.has_enhancer:
            cand_enh = self.config_service.get_models_dir() / "face_swap" / "GFPGANv1.4.onnx"
            if cand_enh.is_file():
                threading.Thread(target=self.swap_service.ensure_enhancer_loaded, args=(cand_enh,), daemon=True).start()
        self._on_live_param_change()
        self.safe_update_controls(self.right_panel)

    def _on_target_mode_change(self, _e=None) -> None:
        mode = self.target_mode_dropdown.value or "largest"
        self.target_index_row.visible = mode == "index"
        self.target_ref_row.visible = mode == "reference"
        self._on_live_param_change()
        self.safe_update_controls(self.right_panel)

    def _on_slider_change(self, _e=None) -> None:
        self.enhance_weight_label.value = f"五官修复融合度: {float(self.enhance_weight_slider.value or 0.75):.2f}"
        self.color_corr_label.value = f"肤色与现场光照自适应: {float(self.color_corr_slider.value or 0.45):.2f}"
        self._on_live_param_change()
        self.safe_update_controls(self.enhance_weight_label, self.color_corr_label)

    def _on_live_param_change(self, e=None) -> None:
        if e is not None and getattr(e, "control", None) is self.keep_mouth_switch:
            self._user_toggled_mouth = True
        if e is not None and getattr(e, "control", None) is self.detect_interval_dropdown:
            self._user_toggled_interval = True
        if self.live_runner.is_running:
            self.live_runner.update_params(
                mirror=bool(self.live_mirror_switch.value),
                swap_enabled=bool(self.live_swap_switch.value),
                keep_mouth=bool(self.keep_mouth_switch.value),
                enhance_face=bool(self.enhance_switch.value),
                enhance_weight=float(self.enhance_weight_slider.value or 0.75),
                color_correction=float(self.color_corr_slider.value or 0.45),
                target_mode=(self.target_mode_dropdown.value or "largest") if self.target_mode_dropdown.value in {"largest", "all"} else "largest",
                detect_interval=int(self.detect_interval_dropdown.value or "2"),
                ai_watermark=bool(self.watermark_switch.value),
            )

    def _on_open_model_manager(self, _e=None) -> None:
        mgr = ModelManager(
            self._page,
            self.config_service,
            family="faceswap",
            model_id=f"faceswap:{self.model_dropdown.value or DEFAULT_FACE_SWAP_MODEL_KEY}",
        )
        dlg = workspace_dialog(
            self._page,
            title="AI 换脸模型管理",
            icon=ft.Icons.DOWNLOAD_FOR_OFFLINE_ROUNDED,
            width=760,
            height=500,
            content=mgr,
            actions=[ft.FilledButton("完成", on_click=lambda _: self._close_model_mgr_dialog())],
            on_close=self._close_model_mgr_dialog,
        )
        self._model_mgr_dlg = dlg
        self._page.show_dialog(dlg)

    def _close_model_mgr_dialog(self) -> None:
        close_dialog(self._page, self._model_mgr_dlg)
        self._model_mgr_dlg = None
        self._refresh_model_badge(do_update=True)

    # -------------------------------------------------------------------------
    # 核心执行入口：图片换脸 / 视频流式换脸 / 摄像头实时换脸
    # -------------------------------------------------------------------------

    async def _on_primary_action_click(self, _e=None) -> None:
        if self.active_tab == "live":
            if self.live_runner.is_running:
                self._stop_live_camera()
            else:
                await self._start_live_camera()
            return

        if not await self._ensure_responsible_use_consent():
            return

        if self.active_tab == "video":
            await self._run_video_swap_action()
        else:
            await self._run_image_swap_action()

    def _on_cancel_task_click(self, _e=None) -> None:
        self.should_cancel = True
        self.progress_text.value = "正在安全中止当前任务…"
        self.safe_update_controls(self.footer_bar)

    @model_action
    async def _run_image_swap_action(self) -> None:
        if not self.target_image_files or not self.has_input():
            return
        self._processing = True
        self.should_cancel = False
        self.cancel_button.visible = True
        self.progress_bar.visible = True
        self.progress_bar.value = 0.0
        # 批量执行前释放界面预览帧缓冲，把内存全部留给全分辨率换脸推理
        self._active_image_bgr = None
        self._active_image_path_key = ""
        self._active_image_swapped_url = ""
        self.safe_update_controls(self.footer_bar)

        try:
            svc = await self._ensure_models_downloaded_and_loaded()
            src_profile: Optional[SourceFaceProfile] = None
            if self.source_path is not None and self.source_path.is_file():
                src_profile = await self._resolve_source_profile(svc)
            ref_emb = await self._resolve_target_ref_embedding(svc) if src_profile is not None else None

            batch_fallback_rules: List[FaceMappingRule] = []
            for p_item in self.target_image_files:
                st_item = self._image_states.get(str(p_item.resolve()))
                if st_item:
                    r_list = self._build_rules_for_slots(svc, st_item.slots, include_bbox=False)
                    if r_list:
                        batch_fallback_rules = r_list
                        break

            target_mode = self.target_mode_dropdown.value or "largest"
            target_idx = int(self.target_index_dropdown.value or "0")
            keep_mouth = bool(self.keep_mouth_switch.value)
            enhance_face = bool(self.enhance_switch.value)
            enhance_weight = float(self.enhance_weight_slider.value or 0.75)
            color_corr = float(self.color_corr_slider.value or 0.45)
            watermark = bool(self.watermark_switch.value)

            total = len(self.target_image_files)
            succeeded = 0
            last_out_path: Optional[Path] = None
            last_preview_url: str = ""
            last_src_path: Optional[Path] = None
            t0 = time.perf_counter()

            for idx, img_path in enumerate(list(self.target_image_files), 1):
                if self.should_cancel or self._left_tool:
                    raise InterruptedError("已取消图片换脸")

                st_cur = self._image_states.get(str(img_path.resolve()))
                file_rules = (
                    self._build_rules_for_slots(svc, st_cur.slots, include_bbox=True, use_orig_bbox=True)
                    if st_cur
                    else []
                )
                if not file_rules and src_profile is None:
                    file_rules = batch_fallback_rules

                self.progress_text.value = f"正在换脸 ({idx}/{total})：{img_path.name}"
                self.progress_bar.value = (idx - 1) / float(total)
                self.safe_update_controls(self.footer_bar)

                out_dir = self.output_options.resolve_dir(img_path)
                ext = img_path.suffix.lower()
                if ext not in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}:
                    ext = ".png"
                out_path = get_unique_path(out_dir / f"{img_path.stem}_swapped{ext}")

                saved_path, preview_bgr = await asyncio.to_thread(
                    svc.swap_image_file,
                    img_path,
                    out_path,
                    src_profile,
                    face_mappings=file_rules or None,
                    target_mode=target_mode,
                    target_index=target_idx,
                    target_ref_emb=ref_emb,
                    keep_mouth=keep_mouth,
                    enhance_face=enhance_face,
                    enhance_weight=enhance_weight,
                    color_correction=color_corr,
                    ai_watermark=watermark,
                    cancelled=lambda: self.should_cancel or self._left_tool,
                )
                self.output_options.set_last_output(saved_path)
                succeeded += 1
                last_out_path = saved_path
                last_src_path = img_path
                # 仅对最后一张结果编码轻量预览 URL，立刻释放大图 numpy 数组避免批量内存堆积
                if idx == total:
                    last_preview_url = encode_frame_jpeg_data_url(preview_bgr, quality=88, max_side=1080) or ""
                del preview_bgr

            elapsed = time.perf_counter() - t0
            self.progress_bar.value = 1.0
            self.progress_text.value = f"已完成 {succeeded}/{total} 张图片换脸（耗时 {elapsed:.1f}s）"
            if last_preview_url and last_out_path is not None and last_src_path is not None:
                for i_p, cand_p in enumerate(self.target_image_files):
                    if cand_p.resolve() == last_src_path.resolve():
                        self.active_image_idx = i_p
                        self.active_image_dropdown.value = str(i_p)
                        break
                st_done = self._get_or_init_image_state(last_src_path)
                self._ensure_active_image_loaded(last_src_path, st_done)
                self._active_image_swapped_url = last_preview_url
                st_done.showing_swapped_preview = True
                self._render_image_canvas_and_strip(last_src_path, st_done)
            self._show_toast(f"图片换脸完成，共导出 {succeeded} 个文件")
        except InterruptedError as exc:
            self.progress_text.value = str(exc) or "已取消"
        finally:
            self._processing = False
            self.cancel_button.visible = False
            self.progress_bar.visible = False
            self.progress_text.visible = True
            self._sync_tab_visibility(do_update=True)

    @model_action
    async def _run_video_swap_action(self) -> None:
        if not self.target_video_files or not self.has_input():
            return
        ok, msg = self.ffmpeg_service.is_ffmpeg_available()
        if not ok:
            self._show_toast(f"视频流式换脸需要 FFmpeg：{msg}（可在其他媒体工具中一键安装）")
            return

        self._processing = True
        self.should_cancel = False
        self.cancel_button.visible = True
        self.progress_bar.visible = True
        self.progress_bar.value = 0.0
        # 启动流式合成前关闭预览解码句柄与预览帧缓冲，防止与 FFmpeg 解码双倍占内存
        self._close_scrub_cap()
        self._active_video_bgr = None
        self._active_video_path_key = ""
        self._active_video_swapped_url = ""
        self.video_canvas_holder.visible = False
        self.video_live_preview_img.visible = False
        self.safe_update_controls(self.video_stage, self.footer_bar)

        loop = asyncio.get_running_loop()
        try:
            svc = await self._ensure_models_downloaded_and_loaded()
            src_profile: Optional[SourceFaceProfile] = None
            if self.source_path is not None and self.source_path.is_file():
                src_profile = await self._resolve_source_profile(svc)
            ref_emb = await self._resolve_target_ref_embedding(svc) if src_profile is not None else None

            batch_fallback_rules: List[FaceMappingRule] = []
            for vp_item in self.target_video_files:
                vst_item = self._video_states.get(str(vp_item.resolve()))
                if vst_item:
                    r_list = self._build_rules_for_slots(svc, vst_item.roster_slots, include_bbox=False)
                    if r_list:
                        batch_fallback_rules = r_list
                        break

            target_mode = self.target_mode_dropdown.value or "largest"
            target_idx = int(self.target_index_dropdown.value or "0")
            keep_mouth = bool(self.keep_mouth_switch.value)
            enhance_face = bool(self.enhance_switch.value)
            enhance_weight = float(self.enhance_weight_slider.value or 0.75)
            color_corr = float(self.color_corr_slider.value or 0.45)
            det_interval = int(self.detect_interval_dropdown.value or "2")
            watermark = bool(self.watermark_switch.value)

            total_vids = len(self.target_video_files)
            succeeded = 0
            t0 = time.perf_counter()

            for v_idx, vid_path in enumerate(list(self.target_video_files), 1):
                if self.should_cancel or self._left_tool:
                    raise InterruptedError("已取消视频换脸")

                vst_cur = self._video_states.get(str(vid_path.resolve()))
                file_rules = self._build_rules_for_slots(svc, vst_cur.roster_slots, include_bbox=False) if vst_cur else []
                if not file_rules and src_profile is None:
                    file_rules = batch_fallback_rules

                out_dir = self.output_options.resolve_dir(vid_path)
                ext = vid_path.suffix.lower() if vid_path.suffix.lower() in VIDEO_EXTENSIONS else ".mp4"
                out_path = get_unique_path(out_dir / f"{vid_path.stem}_swapped{ext}")

                def _on_prog(done_frames: int, total_frames: int, v_name: str = vid_path.name, vi: int = v_idx) -> None:
                    frac = (done_frames / float(total_frames)) if total_frames > 0 else 0.0
                    overall = ((vi - 1) + min(1.0, frac)) / float(total_vids)

                    def _ui() -> None:
                        self.progress_bar.value = overall
                        self.progress_text.value = (
                            f"[{vi}/{total_vids}] {v_name} · 帧 {done_frames}/{total_frames} ({frac * 100:.1f}%)"
                            if total_frames > 0
                            else f"[{vi}/{total_vids}] {v_name} · 已处理 {done_frames} 帧"
                        )
                        self.safe_update_controls(self.footer_bar)

                    loop.call_soon_threadsafe(_ui)

                def _on_preview(frame_bgr: np.ndarray, v_name: str = vid_path.name) -> None:
                    url = encode_frame_jpeg_data_url(frame_bgr, quality=78, max_side=720)
                    if not url:
                        return

                    def _ui_prev() -> None:
                        self.video_live_preview_img.src = url
                        self.video_live_preview_img.visible = True
                        self.video_preview_label.value = f"实时合成预览：{v_name}"
                        self.safe_update_controls(self.video_workspace_box)

                    loop.call_soon_threadsafe(_ui_prev)

                await asyncio.to_thread(
                    svc.swap_video_file,
                    vid_path,
                    out_path,
                    src_profile,
                    face_mappings=file_rules or None,
                    target_mode=target_mode,
                    target_index=target_idx,
                    target_ref_emb=ref_emb,
                    keep_mouth=keep_mouth,
                    enhance_face=enhance_face,
                    enhance_weight=enhance_weight,
                    color_correction=color_corr,
                    detect_interval=det_interval,
                    ai_watermark=watermark,
                    progress=_on_prog,
                    preview=_on_preview,
                    cancelled=lambda: self.should_cancel or self._left_tool,
                )
                self.output_options.set_last_output(out_path)
                succeeded += 1

            elapsed = time.perf_counter() - t0
            self.progress_bar.value = 1.0
            self.progress_text.value = f"已完成 {succeeded}/{total_vids} 个视频流式换脸（耗时 {elapsed:.1f}s）"
            self._show_toast(f"视频换脸完成，共导出 {succeeded} 个视频文件")
        except InterruptedError as exc:
            self.progress_text.value = str(exc) or "已取消视频换脸"
        finally:
            self._processing = False
            self.cancel_button.visible = False
            self.progress_bar.visible = False
            self.progress_text.visible = True
            self.video_live_preview_img.visible = False
            self.video_canvas_holder.visible = True
            if self.target_video_files:
                self._refresh_active_video_workspace(auto_detect=False)
            self._sync_tab_visibility(do_update=True)

    # -------------------------------------------------------------------------
    # 摄像头实时换脸控制（双线程零积压 + 抓拍 + MP4 录制 + 纯净沉浸视图）
    # -------------------------------------------------------------------------

    async def _ensure_macos_camera_permission(self) -> bool:
        from utils.macos_permissions import (
            bundle_declares_usage_description,
            get_camera_status,
            is_macos,
            request_camera_permission,
        )
        if not is_macos():
            return True
        st = get_camera_status()
        if st == "authorized":
            return True
        if not bundle_declares_usage_description("NSCameraUsageDescription"):
            self._show_toast("当前已安装的 MTools.app 外壳缺少摄像头权限声明（增量更新不会改写外层 Info.plist），请更新最新完整安装包后重试")
            return False
        granted = await asyncio.to_thread(request_camera_permission, open_settings=True)
        if not granted:
            self._show_toast("未获得 macOS 摄像头权限，请在弹出的「系统设置 -> 隐私与安全性 -> 摄像头」中勾选授权后重试")
            return False
        return True

    async def _silent_init_camera_names(self) -> None:
        from utils.macos_permissions import is_camera_granted, is_macos
        if is_macos() and not is_camera_granted():
            return
        try:
            cams = await asyncio.to_thread(probe_available_cameras, 6, self.config_service)
            if cams:
                self.camera_dropdown.options = [ft.dropdown.Option(str(idx), label) for idx, label in cams]
                valid_keys = {str(idx) for idx, _ in cams}
                if self.camera_dropdown.value not in valid_keys:
                    self.camera_dropdown.value = str(cams[0][0])
                self.safe_update_controls(self.camera_dropdown)
        except Exception:
            pass

    def _on_live_device_or_res_change(self, _e=None) -> None:
        if not self.live_runner.is_running:
            return
        res_str = self.cam_res_dropdown.value or "1280x720"
        w_str, h_str = res_str.split("x", 1)
        cam_idx = int(self.camera_dropdown.value or "0")
        self.live_fps_text.value = "切换中…"
        self.progress_text.value = f"正在切换至摄像头 #{cam_idx} ({w_str}×{h_str})…"
        self.safe_update_controls(self.live_fps_pill, self.footer_bar)

        def _restart_worker() -> None:
            with self._cam_restart_lock:
                self.live_runner.start(camera_index=cam_idx, width=int(w_str), height=int(h_str))

        threading.Thread(target=_restart_worker, daemon=True, name="faceswap-cam-switch").start()

    async def _on_refresh_cameras(self, _e=None) -> None:
        if not await self._ensure_macos_camera_permission():
            return
        self.progress_text.value = "正在扫描可用摄像头设备…"
        self.safe_update_controls(self.footer_bar)
        cams = await asyncio.to_thread(probe_available_cameras, 6, self.config_service)
        self.camera_dropdown.options = [ft.dropdown.Option(str(idx), label) for idx, label in cams]
        valid_keys = {str(idx) for idx, _ in cams}
        if self.camera_dropdown.value not in valid_keys:
            self.camera_dropdown.value = str(cams[0][0])
        self.progress_text.value = f"已发现 {len(cams)} 个摄像头设备"
        self.safe_update_controls(self.live_stage, self.footer_bar)

    async def _start_live_camera(self) -> None:
        if not await self._ensure_responsible_use_consent():
            return
        if not await self._ensure_macos_camera_permission():
            return

        svc: Optional[FaceSwapService] = None
        src_profile: Optional[SourceFaceProfile] = None
        if self.source_path is not None and self.source_path.is_file():
            try:
                self.process_button.disabled = True
                self.safe_update_controls(self.footer_bar)
                svc = await self._ensure_models_downloaded_and_loaded()
                src_profile = await self._resolve_source_profile(svc)
            except InterruptedError:
                self.progress_bar.visible = False
                self._sync_tab_visibility(do_update=True)
                return
            except Exception as exc:
                self._show_toast(f"模型或源人脸准备失败：{exc}")
                self.progress_bar.visible = False
                self._sync_tab_visibility(do_update=True)
                return
            finally:
                self.progress_bar.visible = False
        else:
            self._show_toast("提示：当前未选择源人脸，将先以原始摄像头画面预览，随时选图即可热切换换脸")

        res_str = self.cam_res_dropdown.value or "1280x720"
        w_str, h_str = res_str.split("x", 1)
        cam_idx = int(self.camera_dropdown.value or "0")

        self.live_runner.update_params(
            service=svc,
            source=src_profile,
            mirror=bool(self.live_mirror_switch.value),
            swap_enabled=bool(self.live_swap_switch.value),
            keep_mouth=bool(self.keep_mouth_switch.value),
            enhance_face=bool(self.enhance_switch.value),
            enhance_weight=float(self.enhance_weight_slider.value or 0.75),
            color_correction=float(self.color_corr_slider.value or 0.45),
            target_mode=(self.target_mode_dropdown.value or "largest") if self.target_mode_dropdown.value in {"largest", "all"} else "largest",
            detect_interval=int(self.detect_interval_dropdown.value or "2"),
            ai_watermark=bool(self.watermark_switch.value),
        )
        self._loop = asyncio.get_running_loop()
        # 首帧到达前保持占位提示可见且 live_frame_img 隐藏，绝不在 src 未填充真实帧时显示空 Image
        self.live_frame_img.visible = False
        self.live_empty_title.value = "正在唤醒摄像头硬件并编译首帧…"
        self.live_empty_sub.value = "首次开启高清五官修复时需数秒初始化 GPU 管线，请稍候"
        self.live_empty_hint.visible = True
        self.live_snapshot_btn.disabled = False
        self.live_record_btn.disabled = False
        self.live_fps_text.value = "启动中…"
        self.live_runner.start(camera_index=cam_idx, width=int(w_str), height=int(h_str))
        self.progress_text.value = f"实时摄像头 #{cam_idx} 运行中"
        self._sync_tab_visibility(do_update=True)

    def _stop_live_camera(self) -> None:
        rec_path = self.live_runner.stop_recording() if self.live_runner.is_recording else None
        self.live_runner.stop()
        if self._immersive_live:
            self._set_immersive_mode(False)
        self.live_frame_img.visible = False
        self.live_frame_img.src = _TRANSPARENT_1PX_PNG
        self.live_empty_title.value = "摄像头实时换脸待机中"
        self.live_empty_sub.value = "先在上方选择一张源参考人脸，点击下方「开启实时摄像头」即可零积压实时预览"
        self.live_empty_hint.visible = True
        self.live_snapshot_btn.disabled = True
        self.live_record_btn.disabled = True
        self.live_record_btn._text_ctrl.value = "录制视频"
        self._sync_stream_btn_visuals(active=False, copy_url="")
        self.live_fps_text.value = "待机"
        if rec_path is not None:
            self._show_toast(f"实时录像已保存：{rec_path}")
        self.progress_text.value = "实时摄像头已停止"
        self._sync_tab_visibility(do_update=True)

    def _on_live_frame_from_worker(self, data_url: str, fps: float, size_wh: tuple[int, int]) -> None:
        if self._disposed or not self._attached or not data_url:
            return
        now = time.monotonic()
        # 限制向 UI 推送频率不超过 ~30 Hz，避免 WebSocket/Flutter 消息管线拥塞
        if now - self._last_live_push_ts < 0.032:
            return
        self._last_live_push_ts = now
        loop = getattr(self, "_loop", None)
        if loop is None:
            return

        def _apply() -> None:
            if self._disposed or not self._attached or not self.live_runner.is_running:
                return
            self.live_frame_img.src = data_url
            first_show = not self.live_frame_img.visible
            if first_show:
                self.live_frame_img.visible = True
                self.live_empty_hint.visible = False
            rec_tag = " · REC" if self.live_runner.is_recording else ""
            live_tag = " · LIVE" if self.live_runner.is_streaming else ""
            raw_tag = "" if self.live_runner.swap_active else " (原画)"
            self.live_fps_text.value = f"{fps:.1f} FPS{raw_tag} · {size_wh[0]}×{size_wh[1]}{rec_tag}{live_tag}"
            if first_show:
                self.safe_update_controls(self.live_stage)
            else:
                self.safe_update_controls(self.live_frame_img, self.live_fps_pill)

        try:
            loop.call_soon_threadsafe(_apply)
        except Exception:
            pass

    def _on_live_error_from_worker(self, message: str) -> None:
        loop = getattr(self, "_loop", None)
        if loop is None:
            return

        def _apply_err() -> None:
            self._stop_live_camera()
            self._show_toast(message)

        try:
            loop.call_soon_threadsafe(_apply_err)
        except Exception:
            pass

    def _on_live_snapshot(self, _e=None) -> None:
        if not self.live_runner.is_running:
            return
        out_dir = self.output_options.resolve_dir()
        stamp = time.strftime("%Y%m%d_%H%M%S")
        out_path = get_unique_path(out_dir / f"faceswap_live_{stamp}.png")
        try:
            self.live_runner.take_snapshot(out_path)
            self.output_options.set_last_output(out_path)
            self.progress_text.value = f"已保存实时抓拍：{out_path}"
            self.safe_update_controls(self.footer_bar)
            self._show_toast(f"抓拍已保存：{out_path.name}")
        except Exception as exc:
            self._show_toast(f"抓拍失败：{exc}")

    def _on_live_toggle_record(self, _e=None) -> None:
        if not self.live_runner.is_running:
            return
        if self.live_runner.is_recording:
            saved = self.live_runner.stop_recording()
            self.live_record_btn._text_ctrl.value = "录制视频"
            if saved is not None:
                self.output_options.set_last_output(saved)
                self.progress_text.value = f"录像已保存：{saved}"
                self._show_toast(f"实时录像已保存：{saved.name}")
            self.safe_update_controls(self.live_record_btn, self.footer_bar)
        else:
            out_dir = self.output_options.resolve_dir()
            stamp = time.strftime("%Y%m%d_%H%M%S")
            out_path = get_unique_path(out_dir / f"faceswap_live_{stamp}.mp4")
            try:
                cur_fps = max(12.0, min(30.0, self.live_runner._fps or 20.0))
                self.live_runner.start_recording(out_path, fps=cur_fps)
                self.live_record_btn._text_ctrl.value = "停止录制"
                self.progress_text.value = f"正在录制实时换脸视频 → {out_path.name}"
                self.safe_update_controls(self.live_record_btn, self.footer_bar)
            except Exception as exc:
                self._show_toast(f"启动录制失败：{exc}")

    def _on_toggle_immersive_live(self, _e=None) -> None:
        self._set_immersive_mode(not self._immersive_live)

    # -------------------------------------------------------------------------
    # 实时直播推流控制（本地免配置 HTTP-MJPEG / FFmpeg RTMP·SRT·UDP）
    # -------------------------------------------------------------------------

    def _sync_stream_btn_visuals(self, *, active: bool, copy_url: str = "") -> None:
        self._active_stream_copy_url = copy_url if active else ""
        self.live_stream_btn._text_ctrl.value = "停止推流" if active else "直播推流"
        self.live_stream_btn._icon_ctrl.color = ft.Colors.RED_ACCENT_200 if active else ft.Colors.ON_SURFACE
        self.live_copy_stream_btn.visible = bool(active and copy_url)

    async def _on_copy_active_stream_url(self, _e=None) -> None:
        if not self._active_stream_copy_url:
            return
        try:
            await ft.Clipboard().set(self._active_stream_copy_url)
            self._show_toast(f"已复制流地址：{self._active_stream_copy_url}")
        except Exception as exc:
            self._show_toast(f"复制失败：{exc}")

    def _on_live_stream_btn_click(self, _e=None) -> None:
        if self.live_runner.is_streaming:
            self.live_runner.stop_streaming()
            self._sync_stream_btn_visuals(active=False)
            self.progress_text.value = "已停止直播推流"
            self.safe_update_controls(self.live_stage, self.footer_bar)
            self._show_toast("直播推流已停止")
            return
        self._open_live_stream_dialog()

    def _open_live_stream_dialog(self) -> None:
        saved_mode = self.config_service.get_config_value("face_swap_stream_mode", "mjpeg")
        if saved_mode not in {"mjpeg", "ffmpeg"}:
            saved_mode = "mjpeg"
        saved_port = str(self.config_service.get_config_value("face_swap_mjpeg_port", 18790))
        saved_lan = bool(self.config_service.get_config_value("face_swap_mjpeg_lan", False))
        saved_url = str(self.config_service.get_config_value("face_swap_stream_url", "udp://127.0.0.1:12345?pkt_size=1316"))
        saved_key = str(self.config_service.get_config_value("face_swap_stream_key", ""))
        saved_bitrate = str(self.config_service.get_config_value("face_swap_stream_bitrate", "2500k"))
        saved_fps = str(self.config_service.get_config_value("face_swap_stream_fps", "25"))

        mode_dd = workspace_dropdown(
            label="推流模式",
            value=saved_mode,
            expand=True,
            dense=True,
            options=[
                ft.dropdown.Option("mjpeg", "本地免配置直连流 (HTTP-MJPEG · 推荐 OBS 媒体源/浏览器源后台采集)"),
                ft.dropdown.Option("ffmpeg", "FFmpeg 直播推流 (RTMP / RTMPS / SRT / UDP / RTSP)"),
            ],
        )

        # 模式 1: 本地 HTTP-MJPEG
        port_tf = workspace_text_field(label="本地监听端口", value=saved_port, width=150, dense=True)
        lan_sw = workspace_switch(label="允许局域网其他设备访问 (0.0.0.0)", value=saved_lan)
        lan_warn_text = ft.Text(
            "安全提示：开启局域网访问后，局域网设备凭完整带令牌 URL 均可观看实时画面；请仅在可信网络中使用。",
            size=11,
            color=ft.Colors.ORANGE,
            visible=bool(saved_lan),
        )
        mjpeg_preview_text = ft.Text(
            f"流地址：http://127.0.0.1:{saved_port}/stream.mjpg?token=<启动后自动生成>",
            size=12,
            selectable=True,
            color=ft.Colors.PRIMARY,
        )

        def _update_mjpeg_label(_e=None) -> None:
            p_str = (port_tf.value or "18790").strip()
            lan_warn_text.visible = bool(lan_sw.value)
            mjpeg_preview_text.value = f"流地址：http://127.0.0.1:{p_str}/stream.mjpg?token=<启动后自动生成>"
            try:
                mjpeg_preview_text.update()
                lan_warn_text.update()
            except Exception:
                pass

        port_tf.on_change = _update_mjpeg_label
        lan_sw.on_change = _update_mjpeg_label
        mjpeg_box = ft.Column(
            controls=[
                ft.Row([port_tf, lan_sw], spacing=14, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                lan_warn_text,
                mjpeg_preview_text,
                ft.Text(
                    "用法：启动后自动复制含随机令牌的完整地址，在 OBS 添加「媒体源」（取消勾选“本地文件”）或「浏览器源」粘贴即可；即使 MTools 最小化也不会黑屏。",
                    size=11.5,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
            ],
            spacing=8,
            tight=True,
            visible=(saved_mode == "mjpeg"),
        )

        # 模式 2: FFmpeg RTMP / SRT / UDP
        url_tf = workspace_text_field(
            label="推流服务器地址 (RTMP / SRT / UDP)",
            hint_text="如 rtmp://live-push.bilivideo.com/live-bvc/ 或 udp://127.0.0.1:12345?pkt_size=1316",
            value=saved_url,
            dense=True,
        )
        key_tf = workspace_text_field(
            label="串流密钥 / 推流码（选填，将保存至本地配置，请勿共享配置文件）",
            value=saved_key,
            password=True,
            can_reveal_password=True,
            dense=True,
        )
        bitrate_dd = workspace_dropdown(
            label="视频码率",
            value=saved_bitrate if saved_bitrate in {"1500k", "2500k", "4000k", "6000k"} else "2500k",
            expand=True,
            dense=True,
            options=[
                ft.dropdown.Option("1500k", "1500 kbps（流畅轻量）"),
                ft.dropdown.Option("2500k", "2500 kbps（720p 推荐）"),
                ft.dropdown.Option("4000k", "4000 kbps（1080p 推荐）"),
                ft.dropdown.Option("6000k", "6000 kbps（高码率画质）"),
            ],
        )
        fps_dd = workspace_dropdown(
            label="推流帧率",
            value=saved_fps if saved_fps in {"15", "20", "25", "30"} else "25",
            expand=True,
            dense=True,
            options=[
                ft.dropdown.Option("15", "15 FPS"),
                ft.dropdown.Option("20", "20 FPS"),
                ft.dropdown.Option("25", "25 FPS（推荐）"),
                ft.dropdown.Option("30", "30 FPS"),
            ],
        )

        def _fill_preset(preset_url: str, clear_key: bool = False) -> None:
            url_tf.value = preset_url
            if clear_key:
                key_tf.value = ""
            try:
                url_tf.update()
                key_tf.update()
            except Exception:
                pass

        preset_row = ft.Row(
            controls=[
                ft.Text("快捷模板:", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.TextButton("OBS 本地 UDP", on_click=lambda _: _fill_preset("udp://127.0.0.1:12345?pkt_size=1316", True)),
                ft.TextButton("OBS 本地 SRT", on_click=lambda _: _fill_preset("srt://127.0.0.1:12345?mode=listener&latency=20000", True)),
                ft.TextButton("B站 RTMP", on_click=lambda _: _fill_preset("rtmp://live-push.bilivideo.com/live-bvc/", False)),
            ],
            spacing=4,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        ffmpeg_box = ft.Column(
            controls=[
                preset_row,
                url_tf,
                key_tf,
                ft.Row([bitrate_dd, fps_dd], spacing=10),
                ft.Text(
                    "自动检测硬件 H.264 编码器（VideoToolbox / NVENC / QSV）低延迟推流，并为 RTMP 自动注入静音 AAC 音轨以兼容各直播平台。",
                    size=11.5,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
            ],
            spacing=8,
            tight=True,
            visible=(saved_mode == "ffmpeg"),
        )

        def _on_mode_select(_e=None) -> None:
            m = mode_dd.value or "mjpeg"
            mjpeg_box.visible = m == "mjpeg"
            ffmpeg_box.visible = m == "ffmpeg"
            try:
                mjpeg_box.update()
                ffmpeg_box.update()
            except Exception:
                pass

        mode_dd.on_select = _on_mode_select

        def _persist_settings() -> dict:
            m = mode_dd.value or "mjpeg"
            try:
                port_val = max(1024, min(65535, int((port_tf.value or "18790").strip())))
            except ValueError:
                raise ValueError("本地监听端口需为 1024 ~ 65535 之间的整数")
            cfg_dict = {
                "mode": m,
                "port": port_val,
                "lan": bool(lan_sw.value),
                "url": (url_tf.value or "").strip(),
                "key": (key_tf.value or "").strip(),
                "bitrate": bitrate_dd.value or "2500k",
                "fps": int(fps_dd.value or "25"),
            }
            self.config_service.set_config_value("face_swap_stream_mode", cfg_dict["mode"])
            self.config_service.set_config_value("face_swap_mjpeg_port", cfg_dict["port"])
            self.config_service.set_config_value("face_swap_mjpeg_lan", cfg_dict["lan"])
            self.config_service.set_config_value("face_swap_stream_url", cfg_dict["url"])
            self.config_service.set_config_value("face_swap_stream_key", cfg_dict["key"])
            self.config_service.set_config_value("face_swap_stream_bitrate", cfg_dict["bitrate"])
            self.config_service.set_config_value("face_swap_stream_fps", str(cfg_dict["fps"]))
            return cfg_dict

        dlg: Optional[ft.AlertDialog] = None

        def _close_dlg(_e=None) -> None:
            close_dialog(self._page, dlg)

        def _save_only(_e=None) -> None:
            try:
                _persist_settings()
                _close_dlg()
                self._show_toast("推流配置已保存")
            except Exception as exc:
                self._show_toast(str(exc))

        async def _save_and_start(_e=None) -> None:
            try:
                conf = _persist_settings()
                if conf["mode"] == "ffmpeg":
                    _ = build_stream_target_url(conf["url"], conf["key"])
                    ok_ff, msg_ff = self.ffmpeg_service.is_ffmpeg_available()
                    if not ok_ff:
                        self._show_toast(f"FFmpeg 推流不可用：{msg_ff}")
                        return
            except Exception as exc:
                self._show_toast(str(exc))
                return

            _close_dlg()
            if not self.live_runner.is_running:
                await self._start_live_camera()
                if not self.live_runner.is_running:
                    return
            await self._activate_configured_stream(conf)

        dlg_body = ft.Column(
            controls=[
                ft.Row([mode_dd]),
                mjpeg_box,
                ffmpeg_box,
            ],
            spacing=12,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        start_label = "立即开始推流" if self.live_runner.is_running else "开启摄像头并推流"
        dlg = workspace_dialog(
            self._page,
            title="实时换脸直播推流配置",
            icon=ft.Icons.PODCASTS_ROUNDED,
            width=560,
            content=dlg_body,
            actions=[
                ft.TextButton("取消", on_click=_close_dlg),
                ft.OutlinedButton("仅保存配置", on_click=_save_only),
                ft.FilledButton(start_label, icon=ft.Icons.PLAY_ARROW_ROUNDED, on_click=_save_and_start),
            ],
            on_close=_close_dlg,
        )
        self._page.show_dialog(dlg)

    async def _activate_configured_stream(self, conf: dict) -> None:
        loop = asyncio.get_running_loop()
        try:
            if conf["mode"] == "mjpeg":
                bind_host = "0.0.0.0" if conf["lan"] else "127.0.0.1"
                stream_url = await asyncio.to_thread(
                    self.live_runner.start_mjpeg_stream,
                    bind_host,
                    int(conf["port"]),
                )
                self._sync_stream_btn_visuals(active=True, copy_url=stream_url)
                self.progress_text.value = f"本地直播流已就绪 → {stream_url}"
                self.safe_update_controls(self.live_stage, self.footer_bar)
                try:
                    await ft.Clipboard().set(stream_url)
                    self._show_toast(f"推流已启动并自动复制流地址：{stream_url}")
                except Exception:
                    self._show_toast(f"推流已启动：{stream_url}")
            else:
                full_target = build_stream_target_url(conf["url"], conf["key"])
                ffmpeg_bin = self.ffmpeg_service.get_ffmpeg_path()
                hw_enc = ""
                try:
                    gpu_encs = self.ffmpeg_service.detect_gpu_encoders() or {}
                    h264_list = gpu_encs.get("h264") or []
                    if h264_list:
                        hw_enc = h264_list[0]
                except Exception:
                    pass

                def _on_push_err(err_msg: str) -> None:
                    def _ui_err() -> None:
                        self._sync_stream_btn_visuals(active=False)
                        self.progress_text.value = err_msg
                        self.safe_update_controls(self.live_stage, self.footer_bar)
                        self._show_toast(err_msg)

                    try:
                        loop.call_soon_threadsafe(_ui_err)
                    except Exception:
                        pass

                self.live_runner.start_ffmpeg_stream(
                    ffmpeg_bin,
                    full_target,
                    fps=int(conf["fps"]),
                    bitrate=str(conf["bitrate"]),
                    hw_encoder=hw_enc,
                    on_stream_error=_on_push_err,
                )
                copy_hint = conf["url"] if conf["url"].lower().startswith(("udp://", "srt://", "rtsp://")) else ""
                self._sync_stream_btn_visuals(active=True, copy_url=copy_hint)
                scheme = full_target.split("://", 1)[0].upper()
                self.progress_text.value = f"{scheme} 直播推流进行中（{conf['bitrate']} · {conf['fps']} FPS）"
                self.safe_update_controls(self.live_stage, self.footer_bar)
                self._show_toast(f"{scheme} 直播推流已启动")
        except Exception as exc:
            self._sync_stream_btn_visuals(active=False)
            self.safe_update_controls(self.live_stage)
            self._show_toast(f"启动推流失败：{exc}")

    def _set_immersive_mode(self, enabled: bool) -> None:
        self._immersive_live = bool(enabled)
        self.header_bar.visible = not enabled
        self.right_panel.visible = False if enabled else (not self._sidebar_collapsed)
        self.live_immersive_btn._text_ctrl.value = "退出纯净视图" if enabled else "纯净视图"
        main_view = getattr(self._page, "_main_view", None)
        if main_view is not None and hasattr(main_view, "set_immersive_fullscreen"):
            try:
                main_view.set_immersive_fullscreen(enabled)
            except Exception:
                pass
        self.safe_update_controls()

    # -------------------------------------------------------------------------
    # 返回与通知辅助
    # -------------------------------------------------------------------------

    def _show_toast(self, message: str) -> None:
        try:
            self._page.show_dialog(ft.SnackBar(ft.Text(message)))
        except Exception:
            logger.info(message)

    def _on_back_click(self, _e=None) -> None:
        if self._immersive_live:
            self._set_immersive_mode(False)
            return
        if callable(self.on_back):
            self.on_back()
