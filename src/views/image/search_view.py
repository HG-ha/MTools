"""
图片搜索视图模块

提供以图搜图功能，支持：
- 本地图片文件上传
- 网络图片URL上传
- 搜索相似图片
- 分页浏览搜索结果
- 结果预览和详情查看
"""

import flet as ft
from components.surface import SurfaceContainer
from components.workspace_ui import ResizableSplitRow, tool_header, workspace_panel, workspace_text_field
import os
import asyncio
from pathlib import Path
from typing import Optional, Dict, List, Any, Callable

from constants import PADDING_LARGE, PADDING_MEDIUM, PADDING_SMALL
from services.sogou_search_service import SogouSearchService
from utils import logger
from utils.file_utils import is_safe_http_url, pick_files
from utils.lifecycle import close_dialog as _close_dlg


class ImageSearchView(ft.Container):
    """图片搜索视图
    
    提供以图搜图的完整界面，包括图片上传、结果展示、分页等功能。
    """
    
    # 支持的图片格式
    SUPPORTED_EXTENSIONS = {
        '.jpg', '.jpeg', '.jfif', '.png', '.webp', '.bmp', 
        '.gif', '.tiff', '.tif', '.ico', '.avif', '.heic', '.heif'
    }
    
    def __init__(self, page: ft.Page, on_back: Optional[Callable] = None):
        super().__init__()
        self._page = page
        self.on_back = on_back
        
        # 初始化服务
        self.search_service = SogouSearchService()
        
        # 设置容器属性
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        
        # 状态变量
        self.current_image_path: Optional[str] = None
        self.current_image_url: Optional[str] = None  # 上传后的图片URL
        self.current_page: int = 1
        self.page_size: int = 20
        self.is_searching: bool = False
        
        # 初始化UI组件
        self._init_ui()
        
    def _init_ui(self):
        """Keep image selection and search together beside the result list."""
        self.local_image_path = None
        self.image_preview = ft.Image(src="", fit=ft.BoxFit.CONTAIN, visible=False,
                                      error_content=ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED))
        self.query_placeholder = ft.Container(ft.Column([
            ft.Icon(ft.Icons.IMAGE_SEARCH, size=36, color=ft.Colors.ON_SURFACE_VARIANT),
            ft.Text("选择搜索图片", size=13),
        ], alignment=ft.MainAxisAlignment.CENTER,
           horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8), alignment=ft.Alignment.CENTER)
        self.image_preview_container = SurfaceContainer(
            ft.Stack([self.query_placeholder, self.image_preview], fit=ft.StackFit.EXPAND),
            surface_role="card",
            height=180, bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT), border_radius=8,
            on_click=self._on_query_preview_click, tooltip="选择搜索图片")
        self.image_path_text = ft.Text("未选择图片", size=12, max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS, color=ft.Colors.ON_SURFACE_VARIANT)
        self.source_mode = ft.RadioGroup(ft.Row([
            ft.Radio(value="local", label="本地图片"), ft.Radio(value="url", label="图片链接"),
        ], spacing=0), value="local", on_change=self._on_source_change)
        self.upload_local_btn = ft.OutlinedButton("选择本地图片", icon=ft.Icons.FOLDER_OPEN,
                                                  on_click=self._on_select_local_image)
        self.url_input = workspace_text_field(label="图片链接", hint_text="https://…",
            on_change=self._on_url_change, on_submit=self._start_search)
        self.local_source = ft.Column([self.upload_local_btn,
            ft.Text("也可以直接拖入图片", size=11, color=ft.Colors.ON_SURFACE_VARIANT)], spacing=4,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.link_source = ft.Container(self.url_input, visible=False)
        self.clear_query_btn = ft.IconButton(ft.Icons.CLOSE, tooltip="清除搜索图片", icon_size=18,
                                             disabled=True, on_click=self._clear_query)
        self.search_btn = ft.FilledButton("开始搜索", icon=ft.Icons.SEARCH,
                                          on_click=self._start_search, disabled=True)
        self.query_panel = workspace_panel(ft.Column([
            ft.Row([ft.Text("搜索图片", size=14, weight=ft.FontWeight.W_600), self.clear_query_btn],
                   alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            self.source_mode, self.local_source, self.link_source,
            self.image_preview_container, self.image_path_text,
            self.search_btn,
            ft.Text("搜索时会将图片提交至搜狗识图", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=10,
           horizontal_alignment=ft.CrossAxisAlignment.STRETCH), scroll=ft.ScrollMode.AUTO, width=280)

        self.progress_ring = ft.ProgressRing(width=16, height=16, stroke_width=2, visible=False)
        self.status_text = ft.Text("", size=12, expand=True, color=ft.Colors.ON_SURFACE_VARIANT)
        self.progress_container = ft.Row([self.progress_ring, self.status_text], spacing=8, visible=False)
        self.results_container = ft.Column(spacing=0, expand=True,
                                           horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.result_count_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.page_prev_btn = ft.IconButton(ft.Icons.CHEVRON_LEFT, tooltip="上一页", disabled=True,
            on_click=lambda _: self._page.run_task(self._go_to_prev_page))
        self.page_next_btn = ft.IconButton(ft.Icons.CHEVRON_RIGHT, tooltip="下一页", disabled=True,
            on_click=lambda _: self._page.run_task(self._go_to_next_page))
        self.page_info_text = ft.Text("", size=12)
        self.pagination_row = ft.Row([self.page_prev_btn, self.page_info_text, self.page_next_btn],
                                      alignment=ft.MainAxisAlignment.END, visible=False, spacing=4)
        self.results_panel = workspace_panel(ft.Column([
            ft.Row([ft.Text("相似图片", size=14, weight=ft.FontWeight.W_600), self.result_count_text],
                   alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            self.progress_container, self.results_container, self.pagination_row,
        ], expand=True, spacing=8), expand=True)
        self.content = ft.Column([
            tool_header("图片搜索", "", self._handle_back),
            ResizableSplitRow(
                self.query_panel,
                self.results_panel,
                page=self._page,
                initial_ratio=0.38,
            ),
        ], expand=True, spacing=10)
        self._init_empty_results()

    @staticmethod
    def _valid_image_url(value):
        from urllib.parse import urlsplit
        try:
            url = urlsplit(value.strip())
            return url.scheme in ("http", "https") and bool(url.hostname)
        except ValueError:
            return False

    def _set_results_placeholder(self, title, description="", icon=ft.Icons.IMAGE_SEARCH):
        self.results_container.scroll = None
        self.results_container.controls = [ft.Container(ft.Column([
            ft.Icon(icon, size=40, color=ft.Colors.ON_SURFACE_VARIANT),
            ft.Text(title, size=14, text_align=ft.TextAlign.CENTER),
            ft.Text(description, size=12, text_align=ft.TextAlign.CENTER,
                    color=ft.Colors.ON_SURFACE_VARIANT),
        ], alignment=ft.MainAxisAlignment.CENTER,
           horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8),
            expand=True, alignment=ft.Alignment.CENTER, padding=16)]
        self.pagination_row.visible = False
        self.page_prev_btn.disabled = self.page_next_btn.disabled = True
        self.result_count_text.value = ""

    def _init_empty_results(self):
        self._set_results_placeholder("选择一张图片开始搜索", "支持本地图片和图片链接")

    def _set_query_image(self, source, *, local):
        self.current_image_path = str(source)
        self.current_image_url = None
        self.current_page = 1
        if local:
            self.local_image_path = str(source)
            self.source_mode.value = "local"
            self.local_source.visible, self.link_source.visible = True, False
        self.image_path_text.value = os.path.basename(str(source)) if local else str(source)
        self.image_preview.src, self.image_preview.visible = str(source), True
        self.query_placeholder.visible = False
        self.search_btn.disabled = False
        self.clear_query_btn.disabled = False
        self._init_empty_results()

    def _clear_query(self, _=None):
        self.local_image_path = self.current_image_path = self.current_image_url = None
        self.current_page = 1
        self.url_input.value = ""
        self.image_preview.src, self.image_preview.visible = "", False
        self.query_placeholder.visible = True
        self.image_path_text.value = "未选择图片"
        self.search_btn.disabled = self.clear_query_btn.disabled = True
        self._init_empty_results()
        self._page.update()

    def _on_source_change(self, _):
        local = self.source_mode.value == "local"
        self.local_source.visible, self.link_source.visible = local, not local
        if local and self.local_image_path:
            self._set_query_image(self.local_image_path, local=True)
        else:
            self.current_image_path = self.current_image_url = None
            self.image_preview.src, self.image_preview.visible = "", False
            self.query_placeholder.visible = True
            self.image_path_text.value = "未选择图片" if local else "粘贴图片链接后点击搜索"
            self.search_btn.disabled = local or not self._valid_image_url(self.url_input.value or "")
            self._init_empty_results()
        self._page.update()

    def _on_url_change(self, _):
        self.current_image_path = self.current_image_url = None
        self.image_preview.src, self.image_preview.visible = "", False
        self.query_placeholder.visible = True
        self.image_path_text.value = "粘贴图片链接后点击搜索"
        self.search_btn.disabled = not self._valid_image_url(self.url_input.value or "")
        self.clear_query_btn.disabled = not bool(self.url_input.value)
        self._init_empty_results()
        self.search_btn.update()
        self.clear_query_btn.update()
        self.results_container.update()
        self.pagination_row.update()
        self.result_count_text.update()
        self.image_preview_container.update()
        self.image_path_text.update()

    async def _on_query_preview_click(self, event):
        if self.is_searching:
            return
        if self.source_mode.value == "local":
            await self._on_select_local_image(event)
        else:
            await self.url_input.focus()

    def _start_search(self, _=None):
        if self.is_searching:
            return
        if self.source_mode.value == "url" and not self._upload_from_url():
            return
        self._page.run_task(self._perform_search)

    async def _on_select_local_image(self, e):
        if self.is_searching:
            return
        result = await pick_files(self._page, allowed_extensions=["jpg", "jpeg", "png", "gif", "bmp", "webp"],
                                  dialog_title="选择要搜索的图片")
        if result and result[0].path and not self.is_searching:
            self._set_query_image(result[0].path, local=True)
            self._page.update()

    def _upload_from_url(self):
        url = (self.url_input.value or "").strip()
        if not self._valid_image_url(url):
            self._show_error("请输入有效的 http 或 https 图片链接")
            return False
        self._set_query_image(url, local=False)
        self._page.update()
        return True

    def _set_searching(self, busy):
        self.is_searching = busy
        self.upload_local_btn.disabled = self.url_input.disabled = self.source_mode.disabled = busy
        self.clear_query_btn.disabled = busy or not bool(self.current_image_path or self.url_input.value)
        self.search_btn.disabled = busy or not bool(self.current_image_path)
        self.progress_container.visible = self.progress_ring.visible = busy

    async def _perform_search(self):
        """执行搜索"""
        logger.debug("开始搜索...")
        
        if not self.current_image_path:
            logger.error("错误: 未选择图片")
            self._show_error("请先上传图片")
            return
            
        if self.is_searching:
            logger.debug("搜索中，跳过")
            return
            
        logger.debug(f"准备搜索图片: {self.current_image_path}")
        self._set_searching(True)
        self._set_results_placeholder("正在搜索相似图片", "请稍候", ft.Icons.SEARCH)
        self.status_text.value = "正在上传图片..."
        self._page.update()
        
        try:
            # 上传图片
            logger.debug("开始上传图片...")
            result = await self.search_service.upload_image(self.current_image_path)
            logger.debug(f"上传结果: {result}")
            
            if not self.search_service.is_upload_success(result):
                self._show_error(f"图片上传失败: {result.get('message', '未知错误')}")
                self._set_results_placeholder("图片未能提交", "请检查图片或稍后重试")
                return
                
            # 保存图片URL
            self.current_image_url = result["image_url"]
            logger.debug(f"图片URL: {self.current_image_url}")
            
            # 重置分页
            self.current_page = 1
            
            # 获取搜索结果
            self.status_text.value = "正在搜索相似图片..."
            self._page.update()
            
            await self._load_search_results()
            
        except Exception as e:
            logger.exception(f"搜索异常: {type(e).__name__}: {str(e)}")
            self._show_error(f"搜索失败: {str(e)}")
            self._set_results_placeholder("搜索未完成", "请稍后重试")
        finally:
            self._set_searching(False)
            self.status_text.value = ""
            self._page.update()
            
    async def _load_search_results(self):
        """加载搜索结果"""
        if not self.current_image_url:
            return False
            
        try:
            # 计算起始位置
            start = (self.current_page - 1) * self.page_size
            
            # 获取相似图片
            search_result = await self.search_service.search_similar_images(
                self.current_image_url,
                start=start,
                page_size=self.page_size
            )
            
            # 解析并显示结果
            self._display_results(search_result)
            return True
            
        except Exception as e:
            self._show_error(f"加载结果失败: {str(e)}")
            self._set_results_placeholder("搜索未完成", "请稍后重试")
            self._page.update()
            return False
            
    def _display_results(self, search_result: Dict):
        """显示搜索结果"""
        self.results_container.controls.clear()
        
        # 获取结果列表
        items = search_result.get("items", [])
            
        if not items:
            self._set_results_placeholder("未找到相似图片", "试试其他图片或更清晰的版本", ft.Icons.SEARCH_OFF)
            self.pagination_row.visible = self.current_page > 1
            self.page_info_text.value = f"第 {self.current_page} 页"
            self.page_prev_btn.disabled = self.current_page <= 1
            self._page.update()
            return
        self.results_container.scroll = ft.ScrollMode.AUTO
        self.result_count_text.value = f"本页 {len(items)} 条结果"

        # 创建结果卡片
        for idx, item in enumerate(items):
            card = self._create_result_card(item, idx)
            if card:
                self.results_container.controls.append(card)
                
        # 更新分页信息
        has_more = search_result.get("has_more", False)
        self.page_info_text.value = f"第 {self.current_page} 页"
        self.page_prev_btn.disabled = self.current_page <= 1
        self.page_next_btn.disabled = not has_more
        self.pagination_row.visible = self.current_page > 1 or has_more
        
        self._page.update()
        
    def _create_result_card(self, item: Dict, index: int) -> Optional[ft.Container]:
        """Show result details as list rows, without another layer of cards."""
        thumb = item.get("thumbUrl") or item.get("thumb_url") or item.get("pic_url") or item.get("picUrl")
        image_url = item.get("pic_url") or item.get("picUrl") or ""
        page_url = item.get("page_url") or item.get("fromUrl") or ""
        actions = []
        if image_url:
            actions.append(ft.TextButton("复制图片链接", icon=ft.Icons.COPY, on_click=lambda _, url=image_url:
                self._page.run_task(self._copy_to_clipboard, url, "图片链接")))
        if page_url:
            actions.append(ft.TextButton("来源网页", icon=ft.Icons.OPEN_IN_NEW,
                                         on_click=lambda _, url=page_url: self._open_url(url)))
        details = []
        if item.get("width") and item.get("height"):
            details.append(f"{item['width']} × {item['height']}")
        if item.get("size"):
            details.append(str(item["size"]))
        return ft.Container(ft.Row([
            SurfaceContainer(ft.Image(src=thumb, fit=ft.BoxFit.COVER,
                error_content=ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED)) if thumb else
                ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED), width=80, height=80,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH, border_radius=6,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS),
            ft.Column([
                ft.Text(item.get("title") or "无标题", size=14, weight=ft.FontWeight.W_500,
                        max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                ft.Text(" · ".join(details), size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Row(actions, spacing=4, wrap=True),
            ], spacing=5, expand=True),
        ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.START),
            padding=ft.Padding.symmetric(vertical=12),
            border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)))

    def _open_url(self, url: str):
        """打开URL"""
        if url:
            self._page.run_task(self._launch_url, url)

    async def _launch_url(self, url: str) -> None:
        if not is_safe_http_url(url):
            self._show_snackbar("已拦截不安全的链接协议（仅支持 http/https）", ft.Colors.ORANGE)
            return
        await ft.UrlLauncher().launch_url(url)
    
    async def _copy_to_clipboard(self, text: str, label: str = "内容"):
        """复制文本到剪贴板"""
        if text:
            await ft.Clipboard().set(text)
            self._show_snackbar(f"{label}已复制到剪贴板", ft.Colors.GREEN)
        else:
            self._show_snackbar(f"{label}为空，无法复制", ft.Colors.ORANGE)
    
    def _show_snackbar(self, message: str, color: str):
        """显示消息提示"""
        snackbar = ft.SnackBar(
            content=ft.Text(message, color=ft.Colors.WHITE),
            bgcolor=color,
            duration=2000,
        )
        self._page.show_dialog(snackbar)
    
    def _handle_back(self, e: ft.ControlEvent = None):
        """处理返回按钮点击"""
        if self.on_back:
            self.on_back(e)
        
    async def _go_to_prev_page(self):
        await self._paginate(-1)
            
    async def _go_to_next_page(self):
        await self._paginate(1)

    async def _paginate(self, direction):
        if self.is_searching or (direction < 0 and self.current_page <= 1) or (
                direction > 0 and self.page_next_btn.disabled):
            return
        previous = self.current_page
        self.current_page += direction
        self._set_searching(True)
        self.page_prev_btn.disabled = self.page_next_btn.disabled = True
        self.status_text.value = f"正在加载第 {self.current_page} 页…"
        self._page.update()
        try:
            if not await self._load_search_results():
                self.current_page = previous
                self.page_info_text.value = f"第 {previous} 页"
                self.pagination_row.visible = previous > 1
                self.page_prev_btn.disabled = previous <= 1
        finally:
            self._set_searching(False)
            self.status_text.value = ""
            self._page.update()
        
    def _show_error(self, message: str):
        """显示错误消息"""
        dialog: Optional[ft.AlertDialog] = None

        def close_err_dialog(e):
            _close_dlg(self._page, dialog)
            
        dialog = ft.AlertDialog(
            title=ft.Text("错误"),
            content=ft.Text(message),
            actions=[
                ft.TextButton("确定", on_click=close_err_dialog),
            ],
        )
        
        self._page.show_dialog(dialog)
    
    def add_files(self, files: list) -> None:
        """从拖放添加文件（只取第一个支持的文件）。"""
        if self.is_searching:
            return
        import os
        all_files = []
        for path in files:
            if path.is_dir():
                for item in path.iterdir():
                    if item.is_file():
                        all_files.append(item)
            else:
                all_files.append(path)
        
        for path in all_files:
            if path.suffix.lower() in self.SUPPORTED_EXTENSIONS:
                self._set_query_image(str(path), local=True)
                self._show_snackbar(f"已加载: {path.name}", ft.Colors.GREEN)
                self._page.update()
                return
        
        self._show_snackbar("图片搜索工具不支持该格式", ft.Colors.ORANGE)
    
    def cleanup(self) -> None:
        """清理视图资源，释放内存。"""
        import gc
        svc = getattr(self, "search_service", None)
        if svc is not None and self._page is not None and hasattr(self._page, "run_task"):
            try:
                self._page.run_task(svc.close)
            except Exception:
                pass
        # 清除回调引用，打破循环引用
        self.on_back = None
        # 清除 UI 内容
        self.content = None
        gc.collect()
