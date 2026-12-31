# -*- coding: utf-8 -*-
"""设置视图：数据存储目录迁移、空间占用细项扫描、一键清理缓存与配置导入导出。"""

from __future__ import annotations

from pathlib import Path
import threading
import os
import platform
from utils import logger
from utils.lifecycle import close_dialog
import flet as ft
from constants import (
    APP_VERSION,
    BUILD_CUDA_VARIANT,
    BORDER_RADIUS_MEDIUM,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PRIMARY_COLOR,
)
from ._compat import pick_files, get_directory_path, save_file


class SettingsStorageMixin:
    """设置视图：数据存储目录迁移、空间占用细项扫描、一键清理缓存与配置导入导出。"""

    def _build_data_dir_section(self) -> ft.Container:
        """构建数据目录设置部分。
        
        Returns:
            数据目录设置容器
        """
        # 分区标题
        section_title: ft.Text = ft.Text(
            "数据存储",
            size=16,
            weight=ft.FontWeight.W_600,
        )
        
        # 当前数据目录显示
        current_dir: Path = self.config_service.get_data_dir()
        default_dir: Path = self.config_service._get_default_data_dir()
        
        # 实际检查目录是否为默认目录
        is_custom: bool = (current_dir.resolve() != default_dir.resolve())
        
        # 如果配置与实际不符，更新配置
        config_is_custom = self.config_service.get_config_value("use_custom_dir", False)
        if config_is_custom != is_custom:
            self.config_service.set_config_value("use_custom_dir", is_custom)
        
        self.data_dir_text: ft.Text = ft.Text(
            str(current_dir),
            size=14,
            color=ft.Colors.ON_SURFACE_VARIANT,
            selectable=True,
        )
        self.models_dir_text = ft.Text(
            f"模型目录：{self.config_service.get_models_dir()}", size=12,
            color=ft.Colors.ON_SURFACE_VARIANT, selectable=True,
        )
        
        # 目录类型单选按钮
        self.dir_type_radio: ft.RadioGroup = ft.RadioGroup(
            content=ft.Row(
                controls=[
                    ft.Radio(
                        value="default",
                        label="默认路径",
                    ),
                    ft.Radio(
                        value="custom",
                        label="自定义路径",
                    ),
                ],
                tight=True, spacing=PADDING_MEDIUM,
            ),
            value="custom" if is_custom else "default",
            on_change=self._on_dir_type_change,
        )
        
        # 浏览按钮
        browse_button: ft.Button = ft.Button(
            content="浏览...",
            icon=ft.Icons.FOLDER_OPEN,
            on_click=self._on_browse_click,
            disabled=not is_custom,
        )
        
        self.browse_button: ft.Button = browse_button
        
        # 打开目录按钮
        open_dir_button: ft.OutlinedButton = ft.OutlinedButton(
            content="打开数据目录",
            icon=ft.Icons.FOLDER,
            on_click=self._on_open_dir_click,
        )
        
        return ft.Container(ft.Column([
            section_title,
            ft.Row([self.dir_type_radio, browse_button, open_dir_button], spacing=10, wrap=True),
            self.data_dir_text,
            self.models_dir_text,
            ft.Text("模型、处理结果和临时文件共用数据目录。请选择空间充足的独立目录。",
                    size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ft.Divider(height=12, color=ft.Colors.OUTLINE_VARIANT),
            ft.Row([
                ft.Text("配置备份", size=16, weight=ft.FontWeight.W_600),
                ft.OutlinedButton("导出配置", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_export_config),
                ft.OutlinedButton("导入配置", icon=ft.Icons.DOWNLOAD, on_click=self._on_import_config),
            ], spacing=12, wrap=True),
            ft.Text("配置导出为明文 JSON，可用于备份或迁移。", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=6))

    def _build_output_settings_section(self) -> ft.Container:
        """构建输出文件设置部分。
        
        Returns:
            输出文件设置容器
        """
        # 分区标题
        section_title: ft.Text = ft.Text(
            "输出文件",
            size=16,
            weight=ft.FontWeight.W_600,
        )
        
        # 获取当前设置
        add_sequence = self.config_service.get_config_value("output_add_sequence", False)
        
        # 文件已存在时添加序号选项
        self.add_sequence_checkbox = ft.Checkbox(
            label="文件已存在时添加序号（不覆盖原文件）",
            value=add_sequence,
            on_change=self._on_add_sequence_change,
        )
        
        return ft.Container(ft.Column([
            section_title, self.add_sequence_checkbox,
            ft.Text("关闭时，所有工具会覆盖同名输出文件。", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=4))

    def _on_add_sequence_change(self, e: ft.ControlEvent) -> None:
        """文件已存在时添加序号选项变更。"""
        self.config_service.set_config_value("output_add_sequence", e.control.value)

    @staticmethod
    def _format_storage_size(num_bytes: int) -> str:
        """格式化字节数为易读容量字符串。"""
        val = max(0, int(num_bytes))
        if val < 1024:
            return f"{val} B"
        if val < 1024 * 1024:
            return f"{val / 1024:.1f} KB"
        if val < 1024 * 1024 * 1024:
            return f"{val / (1024 * 1024):.2f} MB"
        return f"{val / (1024 * 1024 * 1024):.2f} GB"

    def scan_storage_usage(self) -> dict:
        """扫描当前数据目录的分类占用与可安全清理项（跳过活跃/暂停中的下载任务）。"""
        import os
        import re

        data_dir = self.config_service.get_data_dir()
        models_dir = (
            self.config_service.get_models_dir()
            if hasattr(self.config_service, "get_models_dir")
            else (data_dir / "models")
        )
        temp_dir = (
            self.config_service.get_temp_dir()
            if hasattr(self.config_service, "get_temp_dir")
            else (data_dir / "temp")
        )
        tools_dir = data_dir / "tools"
        output_dir = (
            self.config_service.get_output_dir()
            if hasattr(self.config_service, "get_output_dir")
            else (data_dir / "output")
        )
        local_ai_dir = data_dir / "ai_studio"
        local_ai_queue_file = data_dir / "local_ai_gen_queue.json"
        pasted_media_dir = data_dir / "cache" / "pasted_media"
        annotated_refs_dir = data_dir / "cache" / "annotated_refs"

        protected_part_dirs: set[Path] = set()
        protected_part_files: set[Path] = set()
        has_active_store_job = False
        try:
            from services.gguf_model_service import GgufModelService
            gguf_svc = GgufModelService.instance(self.config_service)
            for model_id, task in list(gguf_svc.tasks.items()):
                if task.state in ("queued", "downloading", "paused"):
                    repo_id = model_id.rsplit(":", 1)[0]
                    slug = re.sub(r"[^A-Za-z0-9._-]+", "__", repo_id)
                    protected_part_dirs.add((gguf_svc.models_root / slug).resolve())
                    for pf in list(getattr(task, "part_files", None) or []):
                        if pf:
                            try:
                                protected_part_files.add(Path(pf).resolve())
                            except Exception:
                                pass
        except Exception:
            pass

        active_model_store_job = False
        active_ext_store_job = False
        try:
            from services.model_store import ACTIVE_DOWNLOAD_STATES, get_model_store
            from services.extension_store import get_extension_store
            ms = get_model_store(self.config_service)
            es = get_extension_store(self.config_service)
            active_model_store_job = any(j.state in ACTIVE_DOWNLOAD_STATES for j in ms.jobs.copy().values())
            active_ext_store_job = any(j.state in ACTIVE_DOWNLOAD_STATES for j in es.jobs.copy().values())
            has_active_store_job = active_model_store_job or active_ext_store_job
        except Exception:
            pass

        protected_updater_prefixes = tuple(
            getattr(
                self.config_service,
                "_PROTECTED_UPDATER_PREFIXES",
                ("mtools_update_", "mtools_updater_", "mtools_update.log", ".mtools_patch"),
            )
        )
        has_active_gen_queue = False
        try:
            from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
            has_active_gen_queue = LocalAiGenQueueService.has_any_active_task()
        except Exception:
            pass
        has_active_engine_ops = False
        try:
            from services.local_ai_engine_service import LocalAiEngineService
            eng = LocalAiEngineService._instance
            if eng is not None:
                sd_p = getattr(eng, "_sd_proc", None)
                tts_p = getattr(eng, "_tts_proc", None)
                has_active_engine_ops = bool(
                    getattr(eng, "_active_sd_ops", 0) > 0
                    or getattr(eng, "_active_tts_ops", 0) > 0
                    or getattr(eng, "_active_generations", 0) > 0
                    or (sd_p is not None and sd_p.poll() is None)
                    or (tts_p is not None and tts_p.poll() is None)
                )
        except Exception:
            pass
        has_running_api_server = False
        try:
            from services.local_ai_api_server import LocalAiApiServer
            api_srv = LocalAiApiServer._instance
            if api_srv is not None:
                has_running_api_server = bool(api_srv.is_running)
        except Exception:
            pass
        protect_runtime_temp = has_active_gen_queue or has_active_engine_ops or has_running_api_server

        def _dir_size(root: Path) -> int:
            total = 0
            try:
                for dirpath, _, filenames in os.walk(root):
                    for fn in filenames:
                        fp = Path(dirpath) / fn
                        try:
                            if not fp.is_symlink():
                                total += fp.stat().st_size
                        except OSError:
                            pass
            except OSError:
                pass
            return total

        formal_models_bytes = 0
        model_cache_bytes = 0
        temp_bytes = 0
        temp_items: list[tuple[Path, int]] = []
        model_cache_items: list[tuple[Path, int]] = []

        if models_dir.is_dir():
            for dirpath, dirnames, filenames in os.walk(models_dir, topdown=True):
                cur_dir = Path(dirpath)
                if ".coreml_cache" in dirnames:
                    dirnames.remove(".coreml_cache")
                    cml_dir = cur_dir / ".coreml_cache"
                    sz = _dir_size(cml_dir)
                    model_cache_bytes += sz
                    model_cache_items.append((cml_dir, sz))

                resolved_cur = cur_dir.resolve()
                is_protected_dir = any(
                    resolved_cur == pdir or pdir in resolved_cur.parents
                    for pdir in protected_part_dirs
                )

                for fn in filenames:
                    if fn == ".DS_Store":
                        continue
                    fp = cur_dir / fn
                    try:
                        if fp.is_symlink():
                            continue
                        sz = fp.stat().st_size
                    except OSError:
                        continue

                    lower_fn = fn.lower()
                    is_protected_file = False
                    if protected_part_files:
                        try:
                            is_protected_file = fp.resolve() in protected_part_files
                        except Exception:
                            is_protected_file = False
                    if lower_fn.endswith(".optimized.onnx") or ".cml_fused_" in lower_fn:
                        model_cache_bytes += sz
                        model_cache_items.append((fp, sz))
                    elif lower_fn.endswith((".part", ".tmp", ".download")) or ".download-" in lower_fn:
                        if not is_protected_dir and not is_protected_file and not active_model_store_job:
                            temp_bytes += sz
                            temp_items.append((fp, sz))
                        else:
                            formal_models_bytes += sz
                    else:
                        formal_models_bytes += sz

        if temp_dir.is_dir():
            try:
                for child in temp_dir.iterdir():
                    if child.name == ".DS_Store":
                        continue
                    if child.name.startswith(protected_updater_prefixes):
                        continue
                    if protect_runtime_temp and child.name.startswith((
                        "mtools_sdimg_ref_",
                        "mtools_sdvid_ref_",
                        "mtools_tts_spk_",
                        "mtools_kokoro_chunks_",
                        "mtools_api_",
                    )):
                        continue
                    try:
                        if child.is_symlink():
                            sz = os.lstat(child).st_size
                        elif child.is_dir():
                            sz = _dir_size(child)
                        else:
                            sz = os.lstat(child).st_size
                    except OSError:
                        continue
                    temp_bytes += sz
                    temp_items.append((child, sz))
            except OSError:
                pass

        tools_bytes = 0
        if tools_dir.is_dir():
            for dirpath, _, filenames in os.walk(tools_dir):
                cur_dir = Path(dirpath)
                for fn in filenames:
                    if fn == ".DS_Store":
                        continue
                    fp = cur_dir / fn
                    try:
                        if fp.is_symlink():
                            continue
                        sz = os.lstat(fp).st_size
                    except OSError:
                        continue
                    low_fn = fn.lower()
                    if (low_fn.endswith((".part", ".tmp", ".download")) or ".download-" in low_fn) and not active_ext_store_job:
                        temp_bytes += sz
                        temp_items.append((fp, sz))
                    else:
                        tools_bytes += sz

        output_bytes = _dir_size(output_dir) if output_dir.is_dir() else 0
        local_ai_bytes = (
            (_dir_size(local_ai_dir) if local_ai_dir.is_dir() else 0)
            + (_dir_size(pasted_media_dir) if pasted_media_dir.is_dir() else 0)
            + (_dir_size(annotated_refs_dir) if annotated_refs_dir.is_dir() else 0)
            + (os.lstat(local_ai_queue_file).st_size if local_ai_queue_file.is_file() and not local_ai_queue_file.is_symlink() else 0)
        )

        return {
            "data_dir": data_dir,
            "formal_models_bytes": formal_models_bytes,
            "tools_bytes": tools_bytes,
            "output_bytes": output_bytes,
            "local_ai_bytes": local_ai_bytes,
            "temp_bytes": temp_bytes,
            "model_cache_bytes": model_cache_bytes,
            "reclaimable_bytes": temp_bytes + model_cache_bytes,
            "temp_items": temp_items,
            "model_cache_items": model_cache_items,
        }

    def cleanup_storage_caches(
        self,
        *,
        clean_temp: bool = True,
        clean_model_cache: bool = True,
    ) -> dict:
        """执行安全的缓存与残留清理，绝不触碰已安装模型、活跃/暂停续传分片、对话记录与输出目录。"""
        import shutil

        before = self.scan_storage_usage()
        targets: list[tuple[Path, int]] = []
        if clean_temp:
            targets.extend(before["temp_items"])
        if clean_model_cache:
            targets.extend(before["model_cache_items"])

        freed_bytes = 0
        removed_count = 0
        for path, est_size in targets:
            try:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path, ignore_errors=True)
                elif path.exists() or path.is_symlink():
                    path.unlink(missing_ok=True)
                if not path.exists():
                    freed_bytes += est_size
                    removed_count += 1
            except OSError:
                pass

        try:
            temp_dir_restore = (
                self.config_service.get_temp_dir()
                if hasattr(self.config_service, "get_temp_dir")
                else (before["data_dir"] / "temp")
            )
            temp_dir_restore.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        after = self.scan_storage_usage()
        return {
            "freed_bytes": freed_bytes,
            "removed_count": removed_count,
            "after": after,
        }

    def _apply_storage_stats_to_ui(self, stats: dict) -> None:
        if not hasattr(self, "storage_summary_text"):
            return
        fmt = self._format_storage_size
        reclaim = stats["reclaimable_bytes"]
        self.storage_reclaimable_badge.value = (
            f"可释放缓存 {fmt(reclaim)}" if reclaim > 0 else "当前无冗余缓存"
        )
        self.storage_reclaimable_badge.color = (
            ft.Colors.PRIMARY if reclaim > 0 else ft.Colors.ON_SURFACE_VARIANT
        )
        self.storage_summary_text.value = (
            f"可清理明细：临时文件与中断残留分片 {fmt(stats['temp_bytes'])} · "
            f"模型编译与优化缓存 {fmt(stats['model_cache_bytes'])}\n"
            f"常驻数据占用：正式模型 {fmt(stats['formal_models_bytes'])} · "
            f"扩展组件 {fmt(stats['tools_bytes'])} · "
            f"对话与生成产物 {fmt(stats['local_ai_bytes'])} · "
            f"输出目录 {fmt(stats['output_bytes'])}"
        )
        has_any_cache = reclaim > 0
        if hasattr(self, "clean_all_cache_btn"):
            self.clean_all_cache_btn.disabled = not has_any_cache
        if hasattr(self, "clean_temp_cache_btn"):
            self.clean_temp_cache_btn.disabled = stats["temp_bytes"] <= 0
        if hasattr(self, "clean_model_cache_btn"):
            self.clean_model_cache_btn.disabled = stats["model_cache_bytes"] <= 0
        page = getattr(self, "_saved_page", self._page)
        if page:
            try:
                page.update()
            except Exception:
                pass

    def _refresh_storage_stats_async(self, _e=None) -> None:
        import threading

        if hasattr(self, "storage_reclaimable_badge"):
            self.storage_reclaimable_badge.value = "正在统计..."

        def _worker():
            try:
                stats = self.scan_storage_usage()
                self._apply_storage_stats_to_ui(stats)
            except Exception as ex:
                logger.warning("统计存储空间失败: %s", ex)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_storage_cleanup_async(self, *, clean_temp: bool, clean_model_cache: bool, label: str) -> None:
        import threading

        for attr in ("clean_all_cache_btn", "clean_temp_cache_btn", "clean_model_cache_btn"):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.disabled = True
        page = getattr(self, "_saved_page", self._page)
        if page:
            try:
                page.update()
            except Exception:
                pass

        def _worker():
            try:
                res = self.cleanup_storage_caches(clean_temp=clean_temp, clean_model_cache=clean_model_cache)
                self._apply_storage_stats_to_ui(res["after"])
                if res["removed_count"] > 0:
                    freed_txt = self._format_storage_size(res["freed_bytes"])
                    self._show_snackbar(
                        f"{label}完成：已清理 {res['removed_count']} 项，释放 {freed_txt}",
                        ft.Colors.GREEN,
                    )
                else:
                    self._show_snackbar("当前没有需要清理的缓存项", ft.Colors.BLUE)
            except Exception as ex:
                logger.error("清理缓存失败: %s", ex)
                self._show_snackbar(f"清理失败: {ex}", ft.Colors.RED)
                self._refresh_storage_stats_async()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_open_output_dir_click(self, _e: ft.ControlEvent) -> None:
        """打开输出文件目录。"""
        import subprocess
        output_dir = self.config_service.get_output_dir()
        try:
            system = platform.system()
            if system == "Windows":
                subprocess.run(["explorer", str(output_dir)])
            elif system == "Darwin":
                subprocess.run(["open", str(output_dir)])
            else:
                subprocess.run(["xdg-open", str(output_dir)])
        except Exception as ex:
            self._show_snackbar(f"打开输出目录失败: {ex}", ft.Colors.RED)

    def _build_storage_cleanup_section(self) -> ft.Container:
        """构建空间占用统计与安全缓存清理面板。"""
        self.storage_reclaimable_badge = ft.Text(
            "正在统计...",
            size=12,
            weight=ft.FontWeight.W_500,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.storage_summary_text = ft.Text(
            "正在扫描数据目录各分区占用...",
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
            selectable=True,
        )
        self.clean_all_cache_btn = ft.FilledTonalButton(
            content="一键清理全部缓存",
            icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
            on_click=lambda _: self._run_storage_cleanup_async(
                clean_temp=True, clean_model_cache=True, label="全部缓存清理"
            ),
        )
        self.clean_temp_cache_btn = ft.OutlinedButton(
            content="仅清临时与残留分片",
            icon=ft.Icons.DELETE_SWEEP_OUTLINED,
            on_click=lambda _: self._run_storage_cleanup_async(
                clean_temp=True, clean_model_cache=False, label="临时与残留分片清理"
            ),
        )
        self.clean_model_cache_btn = ft.OutlinedButton(
            content="清理模型编译缓存",
            icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
            on_click=lambda _: self._run_storage_cleanup_async(
                clean_temp=False, clean_model_cache=True, label="模型编译缓存清理"
            ),
        )
        refresh_btn = ft.OutlinedButton(
            content="刷新统计",
            icon=ft.Icons.REFRESH_ROUNDED,
            on_click=self._refresh_storage_stats_async,
        )
        open_output_btn = ft.OutlinedButton(
            content="打开输出目录",
            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
            on_click=self._on_open_output_dir_click,
        )

        self._refresh_storage_stats_async()

        return ft.Container(ft.Column([
            ft.Divider(height=12, color=ft.Colors.OUTLINE_VARIANT),
            ft.Row([
                ft.Text("空间占用与缓存清理", size=16, weight=ft.FontWeight.W_600),
                self.storage_reclaimable_badge,
            ], spacing=10, wrap=True),
            self.storage_summary_text,
            ft.Row([
                self.clean_all_cache_btn,
                self.clean_temp_cache_btn,
                self.clean_model_cache_btn,
                refresh_btn,
                open_output_btn,
            ], spacing=8, run_spacing=6, wrap=True),
            ft.Text(
                "仅清理 temp 临时文件、已中断废弃的 .part/.tmp 分片与模型编译缓存（.coreml_cache / .optimized.onnx），不会删除已安装模型、暂停中的下载任务、对话记录或输出目录文件。",
                size=11,
                color=ft.Colors.ON_SURFACE_VARIANT,
            ),
        ], spacing=6))

    def _refresh_storage_location(self, update=True):
        self.data_dir_text.value = str(self.config_service.get_data_dir())
        self.models_dir_text.value = f"模型目录：{self.config_service.get_models_dir()}"
        if update:
            self.data_dir_text.update()
            self.models_dir_text.update()
        if hasattr(self, "storage_summary_text"):
            self._refresh_storage_stats_async()

    def _restore_storage_radio_ui(self) -> None:
        is_custom = self.config_service.get_data_dir().resolve() != self.config_service._get_default_data_dir().resolve()
        self.dir_type_radio.value = "custom" if is_custom else "default"
        self.browse_button.disabled = not is_custom
        self._page.update()

    def _storage_change_available(self):
        from services.model_store import ACTIVE_DOWNLOAD_STATES, get_model_store
        store = get_model_store(self.config_service)
        from services.extension_store import get_extension_store
        extension_store = get_extension_store(self.config_service)
        from services.gguf_model_service import GgufModelService
        from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
        gguf_tasks = GgufModelService.instance(self.config_service).tasks.copy().values()
        has_active_gguf = any(t.state in ("queued", "downloading") for t in gguf_tasks)
        has_running_queue = LocalAiGenQueueService.has_any_running_task()
        if has_running_queue:
            self._restore_storage_radio_ui()
            self._show_snackbar("请先等待或取消正在执行的本地 AI 生图/生视频任务，再更改数据目录。", ft.Colors.ORANGE)
            return False
        has_active_engine = False
        try:
            from services.local_ai_engine_service import LocalAiEngineService
            eng = LocalAiEngineService._instance
            if eng is not None:
                sd_p = getattr(eng, "_sd_proc", None)
                tts_p = getattr(eng, "_tts_proc", None)
                has_active_engine = bool(
                    getattr(eng, "_active_generations", 0) > 0
                    or getattr(eng, "_active_llama_loads", 0) > 0
                    or getattr(eng, "_active_tts_ops", 0) > 0
                    or getattr(eng, "_active_sd_ops", 0) > 0
                    or (sd_p is not None and sd_p.poll() is None)
                    or (tts_p is not None and tts_p.poll() is None)
                )
        except Exception:
            pass
        if has_active_engine:
            if hasattr(self, "_restore_storage_radio_ui"):
                self._restore_storage_radio_ui()
            self._show_snackbar("请先停止正在执行的本地 AI 推理或生成任务，再更改数据目录。", ft.Colors.ORANGE)
            return False
        if has_active_gguf or any(job.state in ACTIVE_DOWNLOAD_STATES for job in [*store.jobs.copy().values(), *extension_store.jobs.copy().values()]):
            if hasattr(self, "_restore_storage_radio_ui"):
                self._restore_storage_radio_ui()
            self._show_snackbar("请先等待模型或扩展安装完成，或在管理界面取消任务后，再更改数据目录。", ft.Colors.ORANGE)
            return False
        return True

    def _quiesce_local_ai_for_storage_change(self, *, stop_api_server: bool = False) -> list:
        """在用户确认切换/迁移数据目录后才暂停队列并关闭推理服务，返回被暂停的队列实例列表以便失败恢复。"""
        paused_insts: list = []
        try:
            from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
            with LocalAiGenQueueService._instances_lock:
                insts = list(LocalAiGenQueueService._instances.values())
            for inst in insts:
                if not getattr(inst, "_paused", False):
                    paused_insts.append(inst)
            LocalAiGenQueueService.pause_all_instances()
        except Exception:
            pass
        if stop_api_server:
            try:
                from services.local_ai_api_server import LocalAiApiServer
                api_srv = LocalAiApiServer._instance
                if api_srv is not None:
                    api_srv.stop()
            except Exception:
                pass
        try:
            from services.local_ai_engine_service import LocalAiEngineService
            LocalAiEngineService.instance(self.config_service).shutdown_all()
        except Exception:
            pass
        return paused_insts

    @staticmethod
    def _resume_paused_queues(paused_insts: list) -> None:
        for inst in paused_insts or []:
            try:
                inst.set_paused(False)
            except Exception:
                pass

    def _on_dir_type_change(self, e: ft.ControlEvent) -> None:
        """目录类型切换事件处理。
        
        Args:
            e: 控件事件对象
        """
        is_custom: bool = e.control.value == "custom"
        
        if not is_custom:
            if not self._storage_change_available():
                return
            # 切换到默认目录
            old_dir = self.config_service.get_data_dir()
            default_dir = self.config_service._get_default_data_dir()
            
            # 如果新旧目录相同，不做任何操作
            if old_dir.resolve() == default_dir.resolve():
                self.dir_type_radio.value = "default"
                self.browse_button.disabled = True
                self.dir_type_radio.update()
                self.browse_button.update()
                self._show_snackbar("当前已经是默认目录", ft.Colors.ORANGE)
                return
            
            # 更新浏览按钮状态
            self.browse_button.disabled = True
            self.browse_button.update()
            
            # 检查旧目录是否有数据
            has_old_data = self.config_service.check_data_exists(old_dir)
            
            if has_old_data:
                # 有数据，询问是否迁移
                self._show_migrate_dialog(old_dir, default_dir)
            else:
                # 没有数据，直接切换
                paused_insts = self._quiesce_local_ai_for_storage_change(stop_api_server=True)
                if self.config_service.reset_to_default_dir():
                    try:
                        from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
                        LocalAiGenQueueService.stop_instance_for_dir(old_dir)
                    except Exception:
                        pass
                    self._refresh_storage_location()
                    # 单选按钮已经在用户点击时更新了，这里不需要再更新
                    self._show_snackbar("已切换到默认数据目录", ft.Colors.GREEN)
                else:
                    self._resume_paused_queues(paused_insts)
                    # 切换失败，恢复单选按钮状态
                    self.dir_type_radio.value = "custom"
                    self.browse_button.disabled = False
                    self.dir_type_radio.update()
                    self.browse_button.update()
                    self._show_snackbar("切换失败", ft.Colors.RED)
        else:
            # 切换到自定义路径
            self.browse_button.disabled = False
            self.browse_button.update()

    async def _on_browse_click(self, e: ft.ControlEvent) -> None:
        """浏览按钮点击事件处理。
        
        Args:
            e: 控件事件对象
        """
        if not self._storage_change_available():
            return
        folder_path = await get_directory_path(self._page, dialog_title="选择数据存储目录")
        if folder_path:
            # 检查是否需要迁移数据
            old_dir = self.config_service.get_data_dir()
            new_dir = Path(folder_path)
            
            # 如果新旧目录相同或目标在源目录内，阻止操作
            old_res = old_dir.resolve()
            new_res = new_dir.resolve()
            if old_res == new_res:
                self._show_snackbar("新目录与当前目录相同", ft.Colors.ORANGE)
                return
            if new_res.is_relative_to(old_res):
                self._show_snackbar("目标目录不能位于当前数据目录内部", ft.Colors.RED)
                return
            
            # 检查旧目录是否有数据
            has_old_data = self.config_service.check_data_exists(old_dir)
            
            if has_old_data:
                # 有数据，询问是否迁移
                self._show_migrate_dialog(old_dir, new_dir)
            else:
                # 没有数据，直接更改目录
                default_dir = self.config_service._get_default_data_dir()
                is_custom_dir = (new_res != default_dir.resolve())
                paused_insts = self._quiesce_local_ai_for_storage_change(stop_api_server=True)
                if self.config_service.set_data_dir(folder_path, is_custom=is_custom_dir):
                    try:
                        from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
                        LocalAiGenQueueService.stop_instance_for_dir(old_dir)
                    except Exception:
                        pass
                    self._refresh_storage_location()
                    
                    # 更新单选按钮状态
                    self.dir_type_radio.value = "custom" if is_custom_dir else "default"
                    self.browse_button.disabled = not is_custom_dir
                    self.dir_type_radio.update()
                    self.browse_button.update()
                    
                    self._show_snackbar("数据目录已更新", ft.Colors.GREEN)
                else:
                    self._resume_paused_queues(paused_insts)
                    self._show_snackbar("更新数据目录失败", ft.Colors.RED)

    def _show_migrate_dialog(self, old_dir: Path, new_dir: Path) -> None:
        """显示数据迁移确认对话框。
        
        Args:
            old_dir: 旧数据目录
            new_dir: 新数据目录
        """
        def on_migrate(e):
            """选择迁移数据"""
            page = getattr(self, '_saved_page', self._page)
            close_dialog(page, dialog)
            if not self._storage_change_available():
                return
            paused_insts = self._quiesce_local_ai_for_storage_change(stop_api_server=True)
            # 显示迁移进度对话框
            self._show_migrate_progress_dialog(old_dir, new_dir, paused_insts=paused_insts)
        
        def on_no_migrate(e):
            """不迁移数据"""
            page = getattr(self, '_saved_page', self._page)
            close_dialog(page, dialog)
            if not self._storage_change_available():
                return
            paused_insts = self._quiesce_local_ai_for_storage_change(stop_api_server=True)
            # 直接更改目录
            default_dir = self.config_service._get_default_data_dir()
            is_custom_dir = (new_dir.resolve() != default_dir.resolve())
            if self.config_service.set_data_dir(str(new_dir), is_custom=is_custom_dir):
                try:
                    from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
                    LocalAiGenQueueService.stop_instance_for_dir(old_dir)
                except Exception:
                    pass
                self._refresh_storage_location()
                
                # 更新单选按钮状态
                self.dir_type_radio.value = "custom" if is_custom_dir else "default"
                self.browse_button.disabled = not is_custom_dir
                self.dir_type_radio.update()
                self.browse_button.update()
                
                self._show_snackbar("数据目录已更新（未迁移旧数据）", ft.Colors.ORANGE)
            else:
                self._resume_paused_queues(paused_insts)
                self._show_snackbar("更新数据目录失败", ft.Colors.RED)
        
        def on_cancel(e):
            """取消操作"""
            close_dialog(getattr(self, '_saved_page', self._page), dialog)
            
            # 恢复单选按钮状态（因为用户取消了操作）
            current_dir = self.config_service.get_data_dir()
            default_dir = self.config_service._get_default_data_dir()
            is_custom_dir = (current_dir.resolve() != default_dir.resolve())
            self.dir_type_radio.value = "custom" if is_custom_dir else "default"
            self.browse_button.disabled = not is_custom_dir
            self.dir_type_radio.update()
            self.browse_button.update()
        
        dialog = ft.AlertDialog(
            title=ft.Text("发现旧数据", size=18, weight=ft.FontWeight.W_600),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        ft.Text(
                            "旧数据目录中包含数据，是否迁移到新目录？",
                            size=14,
                        ),
                        ft.Container(height=PADDING_MEDIUM),
                        ft.Container(
                            content=ft.Column(
                                controls=[
                                    ft.Text("旧目录:", size=12, weight=ft.FontWeight.W_500),
                                    ft.Text(str(old_dir), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Container(height=PADDING_SMALL),
                                    ft.Text("新目录:", size=12, weight=ft.FontWeight.W_500),
                                    ft.Text(str(new_dir), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=PADDING_SMALL // 2,
                            ),
                            padding=PADDING_MEDIUM,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            border_radius=BORDER_RADIUS_MEDIUM,
                        ),
                        ft.Container(height=PADDING_MEDIUM),
                        ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.BLUE),
                                ft.Text(
                                    "建议迁移数据以保留工具、模型等",
                                    size=12,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                ),
                            ],
                            spacing=PADDING_SMALL,
                        ),
                    ],
                    spacing=0,
                    tight=True,
                ),
                width=500,
            ),
            actions=[
                ft.TextButton("取消", on_click=on_cancel),
                ft.TextButton("不迁移", on_click=on_no_migrate),
                ft.Button(
                    content="迁移数据",
                    on_click=on_migrate,
                    style=ft.ButtonStyle(
                        bgcolor=ft.Colors.PRIMARY,
                        color=ft.Colors.ON_PRIMARY,
                    ),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.show_dialog(dialog)

    def _show_migrate_progress_dialog(self, old_dir: Path, new_dir: Path, *, paused_insts: Optional[list] = None) -> None:
        """显示数据迁移进度对话框。
        
        Args:
            old_dir: 旧数据目录
            new_dir: 新数据目录
        """
        progress_bar = ft.ProgressBar(width=400, value=0)
        progress_text = ft.Text("准备迁移...", size=14)
        
        dialog = ft.AlertDialog(
            title=ft.Text("正在迁移数据", size=18, weight=ft.FontWeight.W_600),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        progress_text,
                        ft.Container(height=PADDING_MEDIUM),
                        progress_bar,
                    ],
                    spacing=0,
                    tight=True,
                ),
                width=500,
            ),
            actions=[],  # 迁移时不显示按钮
        )
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.show_dialog(dialog)
        
        # 在异步任务中执行迁移
        async def migrate_task():
            import asyncio
            
            def progress_callback(current, total, message):
                """进度回调 - 通过 run_task 安全地更新UI"""
                async def _update_migrate_progress():
                    progress_bar.value = current / total if total > 0 else 0
                    progress_text.value = message
                    try:
                        _page = getattr(self, '_saved_page', self._page)
                        if _page:
                            _page.update()
                    except Exception:
                        pass
                try:
                    _page = getattr(self, '_saved_page', self._page)
                    if _page:
                        _page.run_task(_update_migrate_progress)
                except Exception:
                    pass
            
            # 执行迁移
            success, message = await asyncio.to_thread(
                self.config_service.migrate_data,
                old_dir, new_dir, progress_callback
            )
            
            # 关闭进度对话框
            close_dialog(getattr(self, '_saved_page', self._page), dialog)
            
            if success:
                # 迁移完成后重定位队列持久化 JSON 中的绝对路径
                try:
                    from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
                    LocalAiGenQueueService.stop_instance_for_dir(old_dir)
                    LocalAiGenQueueService.rebase_persisted_paths(old_dir, new_dir)
                except Exception:
                    pass
                # 更新配置
                default_dir = self.config_service._get_default_data_dir()
                is_custom_dir = (new_dir.resolve() != default_dir.resolve())
                if self.config_service.set_data_dir(str(new_dir), is_custom=is_custom_dir):
                    self._refresh_storage_location(update=False)
                    
                    # 更新单选按钮状态
                    self.dir_type_radio.value = "custom" if is_custom_dir else "default"
                    self.browse_button.disabled = not is_custom_dir
                    
                    _page = getattr(self, '_saved_page', self._page)
                    if _page:
                        _page.update()
                    
                    self._show_snackbar(f"✓ {message}", ft.Colors.GREEN)
                    
                    # 询问是否删除旧数据
                    await asyncio.sleep(0.5)  # 稍微延迟一下，让用户看到成功消息
                    self._show_delete_old_data_dialog(old_dir)
                else:
                    self._resume_paused_queues(paused_insts or [])
                    self._show_snackbar("更新配置失败", ft.Colors.RED)
            else:
                self._resume_paused_queues(paused_insts or [])
                self._show_snackbar(f"✗ {message}", ft.Colors.RED)
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.run_task(migrate_task)

    def _show_delete_old_data_dialog(self, old_dir: Path) -> None:
        """显示删除旧数据确认对话框。
        
        Args:
            old_dir: 旧数据目录
        """
        def on_delete(e):
            """删除旧数据"""
            close_dialog(getattr(self, '_saved_page', self._page), dialog)
            
            # 在异步任务中执行删除
            async def delete_task():
                import asyncio
                try:
                    import shutil
                    
                    if not old_dir.exists():
                        self._show_snackbar("旧目录不存在", ft.Colors.ORANGE)
                        return
                    cur_dir_res = self.config_service.get_data_dir().resolve()
                    old_dir_res = old_dir.resolve()
                    if old_dir_res == cur_dir_res or cur_dir_res.is_relative_to(old_dir_res):
                        self._show_snackbar("拒绝删除当前正在使用的数据目录", ft.Colors.RED)
                        return
                    try:
                        from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
                        LocalAiGenQueueService.stop_instance_for_dir(old_dir_res)
                    except Exception:
                        pass
                    
                    # 删除旧数据目录中的内容，但保留配置文件、密钥与崩溃日志
                    _config_keep = {"config.json", "config.json.bak", "config.dat", ".vault_key", "native_crash.log"}
                    def _do_delete():
                        count = 0
                        for item in old_dir_res.iterdir():
                            if item.name in _config_keep:
                                continue
                            try:
                                if item.is_symlink():
                                    item.unlink()
                                elif item.is_dir():
                                    shutil.rmtree(item)
                                else:
                                    item.unlink()
                                count += 1
                            except Exception as e:
                                logger.error(f"删除 {item.name} 失败: {e}")
                        return count
                    
                    deleted_count = await asyncio.to_thread(_do_delete)
                    
                    if deleted_count > 0:
                        self._show_snackbar(f"已删除 {deleted_count} 项旧数据（保留了配置文件）", ft.Colors.GREEN)
                    else:
                        self._show_snackbar("没有需要删除的数据", ft.Colors.ORANGE)
                except Exception as e:
                    self._show_snackbar(f"删除失败: {str(e)}", ft.Colors.RED)
            
            self._page.run_task(delete_task)
        
        def on_keep(e):
            """保留旧数据"""
            close_dialog(getattr(self, '_saved_page', self._page), dialog)
            self._show_snackbar("已保留旧数据", ft.Colors.BLUE)
        
        dialog = ft.AlertDialog(
            title=ft.Text("删除旧数据？", size=18, weight=ft.FontWeight.W_600),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        ft.Text(
                            "数据已成功迁移到新目录。",
                            size=14,
                        ),
                        ft.Text(
                            "是否删除旧目录中的数据以释放磁盘空间？",
                            size=14,
                        ),
                        ft.Container(height=PADDING_MEDIUM),
                        ft.Container(
                            content=ft.Column(
                                controls=[
                                    ft.Text("旧目录:", size=12, weight=ft.FontWeight.W_500),
                                    ft.Text(str(old_dir), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=PADDING_SMALL // 2,
                            ),
                            padding=PADDING_MEDIUM,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            border_radius=BORDER_RADIUS_MEDIUM,
                        ),
                        ft.Container(height=PADDING_MEDIUM),
                        ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.BLUE),
                                ft.Text(
                                    "将保留配置文件",
                                    size=12,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                ),
                            ],
                            spacing=PADDING_SMALL,
                        ),
                        ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.WARNING_AMBER, size=16, color=ft.Colors.ORANGE),
                                ft.Text(
                                    "删除后无法恢复，请确认数据已成功迁移",
                                    size=12,
                                    color=ft.Colors.ORANGE,
                                ),
                            ],
                            spacing=PADDING_SMALL,
                        ),
                    ],
                    spacing=PADDING_SMALL // 2,
                    tight=True,
                ),
                width=500,
            ),
            actions=[
                ft.TextButton("保留", on_click=on_keep),
                ft.Button(
                    content="删除",
                    on_click=on_delete,
                    style=ft.ButtonStyle(
                        bgcolor=ft.Colors.ORANGE,
                        color=ft.Colors.WHITE,
                    ),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        
        self._page.show_dialog(dialog)

    def _on_export_config(self, e: ft.ControlEvent) -> None:
        """导出配置为明文 JSON 文件。"""
        async def _do_export():
            result = await save_file(
                self._page,
                dialog_title="导出配置文件",
                file_name="mtools_config.json",
                allowed_extensions=["json"],
            )
            if not result:
                return
            path = Path(result)
            if self.config_service.export_config(path):
                self._show_snackbar(f"配置已导出到 {path.name}", ft.Colors.GREEN)
            else:
                self._show_snackbar("导出失败", ft.Colors.RED)

        self._page.run_task(_do_export)

    def _on_import_config(self, e: ft.ControlEvent) -> None:
        """从明文 JSON 文件导入配置。"""
        async def _do_import():
            result = await pick_files(
                self._page,
                dialog_title="选择配置文件",
                allowed_extensions=["json"],
            )
            if not result:
                return
            path = Path(result[0].path)
            if self.config_service.import_config(path):
                self._show_snackbar("配置已导入，部分设置需重启后生效", ft.Colors.GREEN)
            else:
                self._show_snackbar("导入失败，请检查文件格式", ft.Colors.RED)

        self._page.run_task(_do_import)

    def _on_open_dir_click(self, e: ft.ControlEvent) -> None:
        """打开目录按钮点击事件处理。
        
        Args:
            e: 控件事件对象
        """
        import subprocess
        import platform
        
        data_dir: Path = self.config_service.get_data_dir()
        
        try:
            system: str = platform.system()
            if system == "Windows":
                subprocess.run(["explorer", str(data_dir)])
            elif system == "Darwin":
                subprocess.run(["open", str(data_dir)])
            else:
                subprocess.run(["xdg-open", str(data_dir)])
        except Exception as ex:
            self._show_snackbar(f"打开目录失败: {ex}", ft.Colors.RED)
