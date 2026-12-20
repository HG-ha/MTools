# -*- coding: utf-8 -*-
"""其他工具视图模块。

提供其他类别工具的用户界面。
"""

import sys
from typing import Optional

import flet as ft
from components.workspace_ui import tool_grid, tool_grid_index
from utils.file_utils import wrap_dropzone

from components import FeatureCard
from constants import (
    NAVIGATION_RAIL_WIDTH,
    PADDING_LARGE,
    PADDING_MEDIUM,
)
from services import ConfigService


class OthersView(ft.Container):
    """其他工具视图类。
    
    提供其他工具相关功能的用户界面。
    """

    _keep_mounted: bool = True

    def is_isolated(self) -> bool:
        return True

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        parent_container: Optional[ft.Container] = None
    ) -> None:
        """初始化其他工具视图。
        
        Args:
            page: Flet页面对象
            config_service: 配置服务实例
            parent_container: 父容器（用于视图切换）
        """
        super().__init__()
        self._page: ft.Page = page
        self._saved_page: ft.Page = page  # 保存页面引用
        self.config_service: ConfigService = config_service
        self.parent_container: Optional[ft.Container] = parent_container
        self.expand: bool = True
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 记录当前显示的视图（用于状态恢复）
        self.current_sub_view: Optional[ft.Container] = None
        # 记录当前子视图的类型（用于销毁）
        self.current_sub_view_type: Optional[str] = None
        
        # 滚动偏移量（用于拖放位置计算）
        self._scroll_offset_y: float = 0
        
        # 卡片布局参数（与 FeatureCard 的尺寸匹配）
        # FeatureCard: width=280, height=96, margin=only(left=5, right=0, top=5, bottom=10)
        # Row: spacing=PADDING_LARGE(24), run_spacing=PADDING_LARGE(24)
        # 卡片间的实际步进距离：margin_left + width + margin_right + spacing
        self._content_padding = PADDING_MEDIUM

        # 为按需新建的子类打开方法绑定保活复用包装（需在 _drop_tool_map 与 _build_ui 之前安装）
        self._install_keepalive_wrappers()
        
        # 工具拖放映射表：(工具名称, 支持的扩展名, 打开方法, 视图属性名)
        # None 表示不支持文件拖放
        self._drop_tool_map = [
            *([("Windows更新管理", None, None, None)] if sys.platform == "win32" else []),
            ("图片转URL", {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.gif'}, self._open_image_to_url_view, "image_to_url"),
            ("文件转URL", True, self._open_file_to_url_view, "file_to_url"),  # True 表示接受任何文件
            ("ICP备案查询", None, None, None),
            ("AI证件照", {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tiff', '.tif', '.heic', '.heif'}, self._open_id_photo_view, "id_photo"),
            ("文本翻译", {'.txt', '.md', '.markdown', '.json', '.xml', '.html', '.htm', '.csv', '.log', '.ini', '.cfg', '.conf', '.yaml', '.yml', '.srt', '.vtt', '.ass', '.lrc', '.py', '.js', '.ts', '.java', '.c', '.cpp', '.h', '.cs', '.css', '.sql', '.sh', '.bat', '.ps1'}, self._open_translate_view, "translate"),
            ("PDF 工具箱", {'.pdf', '.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tiff', '.tif'}, self._open_pdf_tool_view, "pdf_tool"),
            ("Word 文档工具", {'.docx'}, self._open_docx_tool_view, "docx_tool"),
            ("批量文件重命名", True, self._open_batch_rename_view, "batch_rename"),
            ("文件哈希与查重", True, self._open_file_hash_view, "file_hash"),
            ("工具流水线", True, self._open_workflow_view, "workflow"),
            ("目录树与代码统计", True, self._open_project_stats_view, "project_stats"),
            ("SVG 压缩与 Data URI", {'.svg'}, self._open_svg_tool_view, "svg_tool"),
            ("压缩包工具箱", True, self._open_archive_tool_view, "archive_tool"),
            ("目录对比与增量同步", True, self._open_dir_sync_view, "dir_sync"),
            ("磁盘空间占用分析", True, self._open_disk_analyzer_view, "disk_analyzer"),
            ("文件口令加密保险箱", True, self._open_file_encrypt_view, "file_encrypt"),
            ("敏感信息一键脱敏", True, self._open_pii_redact_view, "pii_redact"),
            ("代码片段与命令收藏夹", None, None, None),
            ("单位换算与表达式计算", None, None, None),
            ("剪贴板历史与智能路由", None, None, None),
            ("目录监控自动流水线", None, None, None),
            ("本地全文检索与批量替换", True, self._open_fulltext_search_view, "fulltext_search"),
            ("CSV/JSON 聚合与图表生成", {'.csv', '.tsv', '.json'}, self._open_data_chart_view, "data_chart"),
            ("Shamir 密钥分片与口令体检", None, None, None),
            ("Hosts 方案与跨时区对齐", None, None, None),
            ("局域网快传", True, self._open_lan_transfer_view, "lan_transfer"),
            ("Excel 工具", {'.xlsx', '.xlsm', '.csv', '.tsv', '.json'}, self._open_excel_tool_view, "excel_tool"),
            ("系统监控", None, None, None),
            ("PPT 与电子书", {'.pptx', '.epub'}, self._open_pptx_epub_view, "pptx_epub_tool"),
            ("随手记事本", {'.txt', '.md', '.markdown', '.log', '.json', '.yaml', '.yml', '.csv', '.ini', '.conf'}, self._open_notepad_view, "notepad"),
            ("定时提醒", None, None, None),
            ("屏幕贴图与标注", {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tiff', '.tif'}, self._open_screen_pin_view, "screen_pin"),
            ("取色器与标尺", None, None, None),
            ("发票批量汇总", {'.pdf', '.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tiff', '.tif'}, self._open_invoice_extractor_view, "invoice_extractor"),
        ]
        
        # 创建UI组件
        self._build_ui()
    
    def _safe_page_update(self) -> None:
        """安全地更新页面。"""
        page = getattr(self, '_saved_page', self._page)
        if self.current_sub_view is not None and self.current_sub_view_type:
            try:
                from components.navigation_enhancements import decorate_tool_view
                decorate_tool_view(page, f"others.{self.current_sub_view_type}", self.current_sub_view)
            except Exception:
                pass
        if page:
            page.update()
    
    def _hide_search_button(self) -> None:
        """隐藏主视图的搜索按钮（随界面更新一起提交）。"""
        if hasattr(self._page, '_main_view'):
            self._page._main_view.hide_search_button(update=False)
    
    def _show_search_button(self) -> None:
        """显示主视图的搜索按钮（随界面更新一起提交）。"""
        if hasattr(self._page, '_main_view'):
            self._page._main_view.show_search_button(update=False)
    
    def _on_pin_change(self, tool_id: str, is_pinned: bool) -> None:
        """处理置顶状态变化。"""
        if is_pinned:
            self.config_service.pin_tool(tool_id)
            self._show_snackbar("已置顶到推荐")
        else:
            self.config_service.unpin_tool(tool_id)
            self._show_snackbar("已取消置顶")
        
        # 刷新推荐视图
        if hasattr(self._page, '_main_view') and self._page._main_view.recommendations_view:
            self._page._main_view.recommendations_view.refresh()
    
    def _show_snackbar(self, message: str) -> None:
        """显示提示消息。"""
        snackbar = ft.SnackBar(content=ft.Text(message), duration=2000)
        self._page.show_dialog(snackbar)
    
    def _create_card(self, icon, title, description, gradient_colors, on_click, tool_id):
        """创建带置顶功能的卡片，外层包裹 Dropzone 支持拖放。"""
        card = FeatureCard(
            icon=icon,
            title=title,
            description=description,
            gradient_colors=gradient_colors,
            on_click=on_click,
            tool_id=tool_id,
            is_pinned=self.config_service.is_tool_pinned(tool_id),
            on_pin_change=self._on_pin_change,
        )
        return wrap_dropzone(
            card,
            on_dropped=lambda e, oc=on_click: self._on_card_drop(e, oc),
        )

    def _on_card_drop(self, e, on_click) -> None:
        """处理卡片上的文件拖放：打开工具并导入文件。"""
        from utils.file_utils import dropped_file_paths

        files = dropped_file_paths(e)
        if not files:
            return
        # 1. 打开工具
        on_click(None)

        # 2. 延迟导入文件（等待工具 UI 加载）
        async def import_files():
            import asyncio
            await asyncio.sleep(0.3)
            if self.current_sub_view and hasattr(self.current_sub_view, 'add_files'):
                self.current_sub_view.add_files(files)

        self._page.run_task(import_files)
    
    def _build_ui(self) -> None:
        """构建用户界面。"""
        # 功能卡片区域
        feature_cards = tool_grid(
            controls=[
                *([self._create_card(
                    icon=ft.Icons.UPDATE_DISABLED,
                    title="Windows更新管理",
                    description="禁用或恢复Windows自动更新",
                    gradient_colors=("#FF6B6B", "#FFA500"),
                    on_click=lambda _: self._open_windows_update_view(),
                    tool_id="others.windows_update",
                )] if sys.platform == "win32" else []),
                self._create_card(
                    icon=ft.Icons.LINK,
                    title="图片转URL",
                    description="上传图片生成分享链接",
                    gradient_colors=("#667EEA", "#764BA2"),
                    on_click=lambda _: self._open_image_to_url_view(),
                    tool_id="others.image_to_url",
                ),
                self._create_card(
                    icon=ft.Icons.UPLOAD_FILE,
                    title="文件转URL",
                    description="上传文件获取分享链接",
                    gradient_colors=("#F093FB", "#F5576C"),
                    on_click=lambda _: self._open_file_to_url_view(),
                    tool_id="others.file_to_url",
                ),
                self._create_card(
                    icon=ft.Icons.SEARCH,
                    title="ICP备案查询",
                    description="查询域名、APP、小程序的备案信息",
                    gradient_colors=("#43E97B", "#38F9D7"),
                    on_click=lambda _: self._open_icp_query_view(),
                    tool_id="others.icp_query",
                ),
                self._create_card(
                    icon=ft.Icons.BADGE,
                    title="AI证件照",
                    description="智能抠图换底，一键生成证件照",
                    gradient_colors=("#667EEA", "#764BA2"),
                    on_click=lambda _: self._open_id_photo_view(),
                    tool_id="others.id_photo",
                ),
                self._create_card(
                    icon=ft.Icons.TRANSLATE,
                    title="文本翻译",
                    description="支持 AI 翻译和 Bing 翻译，多语言互译",
                    gradient_colors=("#00C9FF", "#92FE9D"),
                    on_click=lambda _: self._open_translate_view(),
                    tool_id="others.translate",
                ),
                self._create_card(
                    icon=ft.Icons.PICTURE_AS_PDF,
                    title="PDF 工具",
                    description="合并、拆分、删页、旋转、加密、水印与图片互转",
                    gradient_colors=("#FF416C", "#FF4B2B"),
                    on_click=lambda _: self._open_pdf_tool_view(),
                    tool_id="others.pdf_tool",
                ),
                self._create_card(
                    icon=ft.Icons.ARTICLE,
                    title="Word 工具",
                    description="DOCX 转 Markdown/HTML/文本、提原图与隐私清理",
                    gradient_colors=("#2193b0", "#6dd5ed"),
                    on_click=lambda _: self._open_docx_tool_view(),
                    tool_id="others.docx_tool",
                ),
                self._create_card(
                    icon=ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
                    title="批量重命名",
                    description="正则替换、递增编号、EXIF/修改日期命名与撤销",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=lambda _: self._open_batch_rename_view(),
                    tool_id="others.batch_rename",
                ),
                self._create_card(
                    icon=ft.Icons.TAG,
                    title="文件哈希",
                    description="MD5/SHA256 校验比对与目录重复文件清理",
                    gradient_colors=("#667EEA", "#764BA2"),
                    on_click=lambda _: self._open_file_hash_view(),
                    tool_id="others.file_hash",
                ),
                self._create_card(
                    icon=ft.Icons.ACCOUNT_TREE,
                    title="工具流水线",
                    description="串联多个工具预设一键批处理，支持 MCP 调用",
                    gradient_colors=("#F7971E", "#FFD200"),
                    on_click=lambda _: self._open_workflow_view(),
                    tool_id="others.workflow",
                ),
                self._create_card(
                    icon=ft.Icons.FOLDER_SPECIAL,
                    title="代码统计",
                    description="生成项目目录结构树并统计各语言代码/注释/空行数",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=lambda _: self._open_project_stats_view(),
                    tool_id="others.project_stats",
                ),
                self._create_card(
                    icon=ft.Icons.POLYLINE,
                    title="SVG 压缩",
                    description="SVG 清理元数据与压缩优化，生成 Data URI / CSS / JSX",
                    gradient_colors=("#FC466B", "#3F5EFB"),
                    on_click=lambda _: self._open_svg_tool_view(),
                    tool_id="others.svg_tool",
                ),
                self._create_card(
                    icon=ft.Icons.FOLDER_ZIP,
                    title="压缩包工具",
                    description="免解压预览 ZIP/TAR、批量打包与 ZIP 中文乱码一键修复",
                    gradient_colors=("#3A7BD5", "#00D2FF"),
                    on_click=lambda _: self._open_archive_tool_view(),
                    tool_id="others.archive_tool",
                ),
                self._create_card(
                    icon=ft.Icons.SYNC,
                    title="目录同步",
                    description="双目录差异比对、Dry-Run 预览与单向增量同步",
                    gradient_colors=("#43cea2", "#185a9d"),
                    on_click=lambda _: self._open_dir_sync_view(),
                    tool_id="others.dir_sync",
                ),
                self._create_card(
                    icon=ft.Icons.PIE_CHART,
                    title="磁盘分析",
                    description="扫描目录体积排行、扩展名占比、大文件与空目录定位",
                    gradient_colors=("#FF512F", "#DD2476"),
                    on_click=lambda _: self._open_disk_analyzer_view(),
                    tool_id="others.disk_analyzer",
                ),
                self._create_card(
                    icon=ft.Icons.ENHANCED_ENCRYPTION,
                    title="文件加密",
                    description="PBKDF2 + AES-256-GCM 认证加密任意文件，防篡改",
                    gradient_colors=("#2C3E50", "#4CA1AF"),
                    on_click=lambda _: self._open_file_encrypt_view(),
                    tool_id="others.file_encrypt",
                ),
                self._create_card(
                    icon=ft.Icons.PRIVACY_TIP,
                    title="信息脱敏",
                    description="自动打码手机号/身份证/邮箱/IP/API Key/JWT 方便分享",
                    gradient_colors=("#FF7E5F", "#FEB47B"),
                    on_click=lambda _: self._open_pii_redact_view(),
                    tool_id="others.pii_redact",
                ),
                self._create_card(
                    icon=ft.Icons.BOOKMARKS,
                    title="代码片段",
                    description="本地持久化管理常用命令、SQL、Prompt 与代码片段",
                    gradient_colors=("#A770EF", "#CF8BF3"),
                    on_click=lambda _: self._open_snippet_vault_view(),
                    tool_id="others.snippet_vault",
                ),
                self._create_card(
                    icon=ft.Icons.STRAIGHTEN,
                    title="单位换算",
                    description="CSS (px/rem/vw)、物理单位换算与安全科学公式计算器",
                    gradient_colors=("#00C9FF", "#92FE9D"),
                    on_click=lambda _: self._open_unit_calc_view(),
                    tool_id="others.unit_calc",
                ),
                self._create_card(
                    icon=ft.Icons.CONTENT_PASTE_SEARCH,
                    title="剪贴板历史",
                    description="本地剪贴板历史搜索置顶，自动识别内容一键发送到对应工具",
                    gradient_colors=("#667EEA", "#764BA2"),
                    on_click=lambda _: self._open_clipboard_history_view(),
                    tool_id="others.clipboard_history",
                ),
                self._create_card(
                    icon=ft.Icons.RADAR,
                    title="目录监控",
                    description="监听指定文件夹新文件落盘，自动执行预设批处理工作流",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=lambda _: self._open_folder_watcher_view(),
                    tool_id="others.folder_watcher",
                ),
                self._create_card(
                    icon=ft.Icons.MANAGE_SEARCH,
                    title="全文检索",
                    description="高速检索代码/文本/PDF/DOCX 内容，支持 Dry-Run 批量替换",
                    gradient_colors=("#FF512F", "#DD2476"),
                    on_click=lambda _: self._open_fulltext_search_view(),
                    tool_id="others.fulltext_search",
                ),
                self._create_card(
                    icon=ft.Icons.BAR_CHART,
                    title="数据图表",
                    description="分组统计 SUM/AVG/COUNT，离线渲染高清柱状/折线/饼图 PNG",
                    gradient_colors=("#4FACFE", "#00F2FE"),
                    on_click=lambda _: self._open_data_chart_view(),
                    tool_id="others.data_chart",
                ),
                self._create_card(
                    icon=ft.Icons.SECURITY,
                    title="密钥分片",
                    description="M-of-N 门限密钥分片与二维码恢复卡，本地口令熵值体检",
                    gradient_colors=("#2C3E50", "#4CA1AF"),
                    on_click=lambda _: self._open_shamir_secret_view(),
                    tool_id="others.shamir_secret",
                ),
                self._create_card(
                    icon=ft.Icons.PUBLIC,
                    title="Hosts 与时区",
                    description="多套 Hosts 环境管理校验，全球会议黄金时段对齐与工作日差",
                    gradient_colors=("#F093FB", "#F5576C"),
                    on_click=lambda _: self._open_hosts_timezone_view(),
                    tool_id="others.hosts_timezone",
                ),
                self._create_card(
                    icon=ft.Icons.WIFI_TETHERING,
                    title="局域网快传",
                    description="手机扫码双向互传大文件/相册照片与共享剪贴板",
                    gradient_colors=("#00C6FF", "#0072FF"),
                    on_click=lambda _: self._open_lan_transfer_view(),
                    tool_id="others.lan_transfer",
                ),
                self._create_card(
                    icon=ft.Icons.TABLE_VIEW,
                    title="Excel 工具",
                    description="免装 Office 预览多表 .xlsx，支持转 CSV/JSON/SQL 及合并拆分",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=lambda _: self._open_excel_tool_view(),
                    tool_id="others.excel_tool",
                ),
                self._create_card(
                    icon=ft.Icons.MONITOR_HEART_OUTLINED,
                    title="系统监控",
                    description="实时监控 CPU 分核热力、内存、上下行网速、网卡 IP 与 Top 进程",
                    gradient_colors=("#FF416C", "#FF4B2B"),
                    on_click=lambda _: self._open_system_monitor_view(),
                    tool_id="others.system_monitor",
                ),
                self._create_card(
                    icon=ft.Icons.SLIDESHOW_OUTLINED,
                    title="PPT 与电子书",
                    description="提取 .pptx/.epub 正文备注转 Markdown、导出原图及 MD 生成 PPTX",
                    gradient_colors=("#EB3349", "#F45C43"),
                    on_click=lambda _: self._open_pptx_epub_view(),
                    tool_id="others.pptx_epub_tool",
                ),
                self._create_card(
                    icon=ft.Icons.EDIT_NOTE_ROUNDED,
                    title="随手记事本",
                    description="系统级快捷键随处呼出悬浮便签（支持贴屏置顶）、实时自动保存与多笔记检索",
                    gradient_colors=("#4776E6", "#8E54E9"),
                    on_click=lambda _: self._open_notepad_view(),
                    tool_id="others.notepad",
                ),
                self._create_card(
                    icon=ft.Icons.ALARM_ON_ROUNDED,
                    title="定时提醒",
                    description="倒计时、定点与周期循环系统桌面通知及右上角悬浮提醒卡，后台自动常驻守候",
                    gradient_colors=("#FF8008", "#FFC837"),
                    on_click=lambda _: self._open_reminder_view(),
                    tool_id="others.reminder",
                ),
                self._create_card(
                    icon=ft.Icons.PUSH_PIN_OUTLINED,
                    title="屏幕贴图与标注",
                    description="截图置顶悬浮贴屏、滚轮缩放改透明度，支持框线/箭头/马赛克/文字标注",
                    gradient_colors=("#EC008C", "#FC6767"),
                    on_click=lambda _: self._open_screen_pin_view(),
                    tool_id="others.screen_pin",
                ),
                self._create_card(
                    icon=ft.Icons.COLORIZE_ROUNDED,
                    title="取色器与标尺",
                    description="放大镜屏幕吸色（多格式代码复制）与拖拽测量屏幕像素间距",
                    gradient_colors=("#3B82F6", "#8B5CF6"),
                    on_click=lambda _: self._open_screen_ruler_picker_view(),
                    tool_id="others.screen_ruler_picker",
                ),
                self._create_card(
                    icon=ft.Icons.RECEIPT_LONG_OUTLINED,
                    title="发票批量汇总",
                    description="离线识别电子 PDF/拍照发票与行程单，重复检测并导出带公式 Excel",
                    gradient_colors=("#0BA360", "#3CBA92"),
                    on_click=lambda _: self._open_invoice_extractor_view(),
                    tool_id="others.invoice_extractor",
                ),
            ],
            wrap=True,
            spacing=PADDING_LARGE,
            run_spacing=PADDING_LARGE,
            alignment=ft.MainAxisAlignment.START,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )

        self._feature_grid = feature_cards
        from components.navigation_enhancements import CategoryFilterBar, apply_category_grid_filter

        def _on_filter(subgroup: str, query: str, compact: bool) -> None:
            vis, tot = apply_category_grid_filter(
                self._feature_grid,
                category_key="others",
                subgroup=subgroup,
                query=query,
                compact_families=compact,
            )
            self._filter_bar.set_match_count(vis, tot)
            try:
                if getattr(self, "page", None) is not None:
                    self.update()
            except Exception:
                pass

        self._filter_bar = CategoryFilterBar(
            "others",
            on_filter_change=_on_filter,
            total_count=len(feature_cards.controls),
            supports_compact_families=False,
        )
        
        # 组装视图
        self.content = ft.Column(
            controls=[
                self._filter_bar,
                feature_cards,
            ],
            spacing=PADDING_MEDIUM,
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.START,
            alignment=ft.MainAxisAlignment.START,
            expand=True,
            width=float('inf'),  # 占满可用宽度
            on_scroll=self._on_scroll,
        )
    
    def _on_scroll(self, e: ft.OnScrollEvent) -> None:
        """跟踪滚动位置。"""
        self._scroll_offset_y = e.pixels
    
    def _open_windows_update_view(self) -> None:
        """打开Windows更新管理视图。"""
        # 记录工具使用次数
        from utils import get_tool
        tool_meta = get_tool("others.windows_update")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        
        # 隐藏搜索按钮
        self._hide_search_button()
        
        from views.others.windows_update_view import WindowsUpdateView
        
        if not self.parent_container:
            self._show_message("无法打开视图")
            return
        
        # 创建Windows更新视图
        windows_update_view = WindowsUpdateView(
            page=self._saved_page,
            on_back=lambda: self._restore_main_view(),
        )
        
        # 保存当前子视图
        self.current_sub_view = windows_update_view
        self.current_sub_view_type = "windows_update"
        
        # 切换到子视图
        self.parent_container.content = windows_update_view
        self._safe_page_update()
    
    def _open_image_to_url_view(self) -> None:
        """打开图片转URL视图。"""
        # 记录工具使用次数
        from utils import get_tool
        tool_meta = get_tool("others.image_to_url")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        
        # 隐藏搜索按钮
        self._hide_search_button()
        
        from views.others.image_to_url_view import ImageToUrlView
        
        if not self.parent_container:
            self._show_message("无法打开视图")
            return
        
        # 创建图片转URL视图
        image_to_url_view = ImageToUrlView(
            page=self._saved_page,
            on_back=lambda: self._restore_main_view(),
        )
        
        # 保存当前子视图
        self.current_sub_view = image_to_url_view
        self.current_sub_view_type = "image_to_url"
        
        # 切换到子视图
        self.parent_container.content = image_to_url_view
        self._safe_page_update()
    
    def _open_file_to_url_view(self) -> None:
        """打开文件转URL视图。"""
        # 记录工具使用次数
        from utils import get_tool
        tool_meta = get_tool("others.file_to_url")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        
        # 隐藏搜索按钮
        self._hide_search_button()
        
        from views.others.file_to_url_view import FileToUrlView
        
        if not self.parent_container:
            self._show_message("无法打开视图")
            return
        
        # 创建文件转URL视图
        file_to_url_view = FileToUrlView(
            page=self._saved_page,
            on_back=lambda: self._restore_main_view(),
        )
        
        # 保存当前子视图
        self.current_sub_view = file_to_url_view
        self.current_sub_view_type = "file_to_url"
        
        # 切换到子视图
        self.parent_container.content = file_to_url_view
        self._safe_page_update()
    
    def _open_icp_query_view(self) -> None:
        """打开ICP备案查询视图。"""
        # 记录工具使用次数
        from utils import get_tool
        tool_meta = get_tool("others.icp_query")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        
        # 隐藏搜索按钮
        self._hide_search_button()
        
        from views.others.icp_query_view import ICPQueryView
        
        if not self.parent_container:
            self._show_message("无法打开视图")
            return
        
        # 创建ICP查询视图
        icp_query_view = ICPQueryView(
            page=self._saved_page,
            config_service=self.config_service,
            on_back=lambda: self._restore_main_view(),
        )
        
        # 保存当前子视图
        self.current_sub_view = icp_query_view
        self.current_sub_view_type = "icp_query"
        
        # 切换到子视图
        self.parent_container.content = icp_query_view
        self._safe_page_update()
    
    def _open_id_photo_view(self) -> None:
        """打开AI证件照视图。"""
        # 记录工具使用次数
        from utils import get_tool
        tool_meta = get_tool("others.id_photo")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        
        # 隐藏搜索按钮
        self._hide_search_button()
        
        from views.others.id_photo_view import IDPhotoView
        
        if not self.parent_container:
            self._show_message("无法打开视图")
            return
        
        # 创建AI证件照视图
        id_photo_view = IDPhotoView(
            page=self._saved_page,
            config_service=self.config_service,
            on_back=lambda: self._restore_main_view(),
        )
        
        # 保存当前子视图
        self.current_sub_view = id_photo_view
        self.current_sub_view_type = "id_photo"
        
        # 切换到子视图
        self.parent_container.content = id_photo_view
        self._safe_page_update()
    
    def _open_translate_view(self) -> None:
        """打开文本翻译视图。"""
        # 记录工具使用次数
        from utils import get_tool
        tool_meta = get_tool("others.translate")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        
        # 隐藏搜索按钮
        self._hide_search_button()
        
        from views.others.translate_view import TranslateView
        
        if not self.parent_container:
            self._show_message("无法打开视图")
            return
        
        # 创建翻译视图
        translate_view = TranslateView(
            page=self._saved_page,
            config_service=self.config_service,
            on_back=lambda: self._restore_main_view(),
        )
        
        # 保存当前子视图
        self.current_sub_view = translate_view
        self.current_sub_view_type = "translate"
        
        # 切换到子视图
        self.parent_container.content = translate_view
        self._safe_page_update()

    def _open_pdf_tool_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.pdf_tool")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.pdf_tool_view import PdfToolView
        view = PdfToolView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "pdf_tool"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_docx_tool_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.docx_tool")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.docx_tool_view import DocxToolView
        view = DocxToolView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "docx_tool"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_batch_rename_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.batch_rename")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.batch_rename_view import BatchRenameView
        view = BatchRenameView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "batch_rename"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_file_hash_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.file_hash")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.file_hash_view import FileHashView
        view = FileHashView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "file_hash"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_workflow_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.workflow")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.workflow_view import WorkflowView
        view = WorkflowView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "workflow"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_project_stats_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.project_stats")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.project_stats_view import ProjectStatsView
        view = ProjectStatsView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "project_stats"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_svg_tool_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.svg_tool")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.svg_tool_view import SvgToolView
        view = SvgToolView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "svg_tool"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_archive_tool_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.archive_tool")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.archive_tool_view import ArchiveToolView
        view = ArchiveToolView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "archive_tool"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_dir_sync_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.dir_sync")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.dir_sync_view import DirSyncView
        view = DirSyncView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "dir_sync"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_disk_analyzer_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.disk_analyzer")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.disk_analyzer_view import DiskAnalyzerView
        view = DiskAnalyzerView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "disk_analyzer"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_file_encrypt_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.file_encrypt")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.file_encrypt_view import FileEncryptView
        view = FileEncryptView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "file_encrypt"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_pii_redact_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.pii_redact")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.pii_redact_view import PiiRedactView
        view = PiiRedactView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "pii_redact"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_snippet_vault_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.snippet_vault")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.snippet_vault_view import SnippetVaultView
        view = SnippetVaultView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "snippet_vault"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_unit_calc_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.unit_calc")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.unit_calc_view import UnitCalcView
        view = UnitCalcView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "unit_calc"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_clipboard_history_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.clipboard_history")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.clipboard_history_view import ClipboardHistoryView
        view = ClipboardHistoryView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "clipboard_history"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_folder_watcher_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.folder_watcher")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.folder_watcher_view import FolderWatcherView
        view = FolderWatcherView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "folder_watcher"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_fulltext_search_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.fulltext_search")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.fulltext_search_view import FulltextSearchView
        view = FulltextSearchView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "fulltext_search"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_data_chart_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.data_chart")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.data_chart_view import DataChartView
        view = DataChartView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "data_chart"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_shamir_secret_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.shamir_secret")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.shamir_secret_view import ShamirSecretView
        view = ShamirSecretView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "shamir_secret"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_hosts_timezone_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.hosts_timezone")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.hosts_timezone_view import HostsTimezoneView
        view = HostsTimezoneView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "hosts_timezone"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_lan_transfer_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.lan_transfer")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.lan_transfer_view import LanTransferView
        view = LanTransferView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "lan_transfer"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_excel_tool_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.excel_tool")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.excel_tool_view import ExcelToolView
        view = ExcelToolView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "excel_tool"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_system_monitor_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.system_monitor")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.system_monitor_view import SystemMonitorView
        view = SystemMonitorView(page=self._saved_page, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "system_monitor"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_pptx_epub_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.pptx_epub_tool")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.pptx_epub_view import PptxEpubView
        view = PptxEpubView(page=self._saved_page, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "pptx_epub_tool"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_notepad_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.notepad")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.notepad_view import NotepadView
        view = NotepadView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "notepad"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_reminder_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.reminder")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.reminder_view import ReminderView
        view = ReminderView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "reminder"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_screen_pin_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.screen_pin")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.screen_pin_view import ScreenPinView
        view = ScreenPinView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "screen_pin"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_screen_ruler_picker_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.screen_ruler_picker")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.screen_ruler_picker_view import ScreenRulerPickerView
        view = ScreenRulerPickerView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "screen_ruler_picker"
        self.parent_container.content = view
        self._safe_page_update()

    def _open_invoice_extractor_view(self) -> None:
        from utils import get_tool
        tool_meta = get_tool("others.invoice_extractor")
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        self._hide_search_button()
        if not self.parent_container:
            return
        from views.others.invoice_extractor_view import InvoiceExtractorView
        view = InvoiceExtractorView(page=self._saved_page, config_service=self.config_service, on_back=lambda: self._restore_main_view())
        self.current_sub_view = view
        self.current_sub_view_type = "invoice_extractor"
        self.parent_container.content = view
        self._safe_page_update()
    
    def open_tool(self, tool_name: str) -> None:
        """根据工具名称打开对应的工具。
        
        Args:
            tool_name: 工具名称，如 "windows_update", "image_to_url", "file_to_url", "icp_query", "id_photo" 等
        """
        # 如果当前已经打开了该工具，直接返回现有视图，不创建新实例
        if self.current_sub_view_type == tool_name and self.current_sub_view is not None:
            # 确保当前视图显示在容器中
            if self.parent_container and self.parent_container.content != self.current_sub_view:
                self.parent_container.content = self.current_sub_view
                self._safe_page_update()
            return

        # 跨工具直跳（如 ⌘K）时先回收旧子视图，防止后台轮询或监听泄漏
        if self.current_sub_view is not None:
            self._dispose_current_sub_view()
        
        # 工具名称到方法的映射
        tool_map = {
            "windows_update": self._open_windows_update_view,
            "image_to_url": self._open_image_to_url_view,
            "file_to_url": self._open_file_to_url_view,
            "icp_query": self._open_icp_query_view,
            "id_photo": self._open_id_photo_view,
            "translate": self._open_translate_view,
            "pdf_tool": self._open_pdf_tool_view,
            "docx_tool": self._open_docx_tool_view,
            "batch_rename": self._open_batch_rename_view,
            "file_hash": self._open_file_hash_view,
            "workflow": self._open_workflow_view,
            "project_stats": self._open_project_stats_view,
            "svg_tool": self._open_svg_tool_view,
            "archive_tool": self._open_archive_tool_view,
            "dir_sync": self._open_dir_sync_view,
            "disk_analyzer": self._open_disk_analyzer_view,
            "file_encrypt": self._open_file_encrypt_view,
            "pii_redact": self._open_pii_redact_view,
            "snippet_vault": self._open_snippet_vault_view,
            "unit_calc": self._open_unit_calc_view,
            "clipboard_history": self._open_clipboard_history_view,
            "folder_watcher": self._open_folder_watcher_view,
            "fulltext_search": self._open_fulltext_search_view,
            "data_chart": self._open_data_chart_view,
            "shamir_secret": self._open_shamir_secret_view,
            "hosts_timezone": self._open_hosts_timezone_view,
            "lan_transfer": self._open_lan_transfer_view,
            "excel_tool": self._open_excel_tool_view,
            "system_monitor": self._open_system_monitor_view,
            "pptx_epub_tool": self._open_pptx_epub_view,
            "notepad": self._open_notepad_view,
            "reminder": self._open_reminder_view,
            "screen_pin": self._open_screen_pin_view,
            "screen_ruler_picker": self._open_screen_ruler_picker_view,
            "invoice_extractor": self._open_invoice_extractor_view,
        }
        
        # 查找并调用对应的方法
        if tool_name in tool_map:
            tool_map[tool_name]()
    
    def _install_keepalive_wrappers(self) -> None:
        """包装 OthersView 子工具打开方法：切换前回收闲置子视图，重开时直接复用保活实例。"""
        method_to_tool = {
            "_open_windows_update_view": "windows_update",
            "_open_image_to_url_view": "image_to_url",
            "_open_file_to_url_view": "file_to_url",
            "_open_icp_query_view": "icp_query",
            "_open_id_photo_view": "id_photo",
            "_open_translate_view": "translate",
            "_open_pdf_tool_view": "pdf_tool",
            "_open_docx_tool_view": "docx_tool",
            "_open_batch_rename_view": "batch_rename",
            "_open_file_hash_view": "file_hash",
            "_open_workflow_view": "workflow",
            "_open_project_stats_view": "project_stats",
            "_open_svg_tool_view": "svg_tool",
            "_open_archive_tool_view": "archive_tool",
            "_open_dir_sync_view": "dir_sync",
            "_open_disk_analyzer_view": "disk_analyzer",
            "_open_file_encrypt_view": "file_encrypt",
            "_open_pii_redact_view": "pii_redact",
            "_open_snippet_vault_view": "snippet_vault",
            "_open_unit_calc_view": "unit_calc",
            "_open_clipboard_history_view": "clipboard_history",
            "_open_folder_watcher_view": "folder_watcher",
            "_open_fulltext_search_view": "fulltext_search",
            "_open_data_chart_view": "data_chart",
            "_open_shamir_secret_view": "shamir_secret",
            "_open_hosts_timezone_view": "hosts_timezone",
            "_open_lan_transfer_view": "lan_transfer",
            "_open_excel_tool_view": "excel_tool",
            "_open_system_monitor_view": "system_monitor",
            "_open_pptx_epub_view": "pptx_epub_tool",
            "_open_notepad_view": "notepad",
            "_open_reminder_view": "reminder",
            "_open_screen_pin_view": "screen_pin",
            "_open_screen_ruler_picker_view": "screen_ruler_picker",
            "_open_invoice_extractor_view": "invoice_extractor",
        }
        for attr_name, tool_name in method_to_tool.items():
            orig_fn = getattr(self, attr_name, None)
            if not callable(orig_fn):
                continue

            def _make_wrapper(fn=orig_fn, t_name=tool_name):
                def _wrapped() -> None:
                    if self.current_sub_view_type == t_name and self.current_sub_view is not None:
                        if self.parent_container and self.parent_container.content != self.current_sub_view:
                            self.parent_container.content = self.current_sub_view
                            self._safe_page_update()
                        return
                    if self.current_sub_view is not None:
                        self._dispose_current_sub_view()
                    from services.active_tools_service import ActiveToolsManager
                    retained = ActiveToolsManager.instance().get_retained_view(f"others.{t_name}")
                    if retained is not None:
                        from utils import get_tool
                        tool_meta = get_tool(f"others.{t_name}")
                        if tool_meta:
                            self.config_service.record_tool_usage(tool_meta.name)
                        self._hide_search_button()
                        if self.parent_container:
                            self.current_sub_view = retained
                            self.current_sub_view_type = t_name
                            self.parent_container.content = retained
                            self._safe_page_update()
                        return
                    fn()
                return _wrapped

            setattr(self, attr_name, _make_wrapper())

    def _dispose_current_sub_view(self) -> None:
        """销毁当前活跃子视图并清理其后台资源（若忙碌或已固定后台常驻则保活）。"""
        if self.current_sub_view is not None:
            view_instance = self.current_sub_view
            if self.current_sub_view_type:
                from services.active_tools_service import ActiveToolsManager
                if ActiveToolsManager.instance().try_retain(
                    self, "others", self.current_sub_view_type, view_instance
                ):
                    self.current_sub_view = None
                    self.current_sub_view_type = None
                    return
            if hasattr(view_instance, "cleanup"):
                try:
                    view_instance.cleanup()
                except Exception:
                    pass
        self.current_sub_view = None
        self.current_sub_view_type = None

    def _restore_main_view(self) -> None:
        """恢复到主视图（使用路由导航）。"""
        self._dispose_current_sub_view()

        # 直接恢复主界面（配合常驻隔离槽位毫秒级返回）
        if self.parent_container:
            self.parent_container.content = self
            self._show_search_button()
            self._safe_page_update()
    
    def _show_message(self, message: str) -> None:
        """显示消息提示。
        
        Args:
            message: 消息内容
        """
        snackbar = ft.SnackBar(
            content=ft.Text(message),
            duration=3000,
        )
        self._saved_page.show_dialog(snackbar)
    
    def restore_state(self) -> bool:
        """恢复视图状态。
        
        当用户从其他类型视图返回时，恢复之前的状态。
        
        Returns:
            是否恢复了子视图（True表示已恢复子视图，False表示需要显示主视图）
        """
        if self.current_sub_view and self.parent_container:
            # 恢复到子视图
            self.parent_container.content = self.current_sub_view
            self._safe_page_update()
            return True
        return False
    
    def handle_dropped_files_at(self, files: list, x: int, y: int) -> None:
        """处理拖放到指定位置的文件。
        
        Args:
            files: 文件路径列表（Path 对象）
            x: 鼠标 X 坐标（相对于窗口客户区）
            y: 鼠标 Y 坐标（相对于窗口客户区）
        """
        # 如果当前显示的是子视图，让子视图处理
        if self.current_sub_view and hasattr(self.current_sub_view, 'add_files'):
            self.current_sub_view.add_files(files)
            return
        
        # 计算点击的是哪个工具卡片
        nav_width = NAVIGATION_RAIL_WIDTH  # 导航栏宽度
        title_height = 32  # 系统标题栏高度
        
        # 调整坐标（减去导航栏、标题栏，加上滚动偏移量）
        local_x = x - nav_width - self._content_padding
        local_y = y - title_height - self._content_padding + self._scroll_offset_y
        
        if local_x < 0 or local_y < 0:
            self._show_message("请将文件拖放到工具卡片上")
            return
        
        # 计算行列
        window_width = self._saved_page.window.width or 1000
        content_width = window_width - nav_width - self._content_padding * 2
        index = tool_grid_index(window_width, content_width, local_x, local_y)
        
        if index < 0 or index >= len(self._drop_tool_map):
            self._show_message("请将文件拖放到工具卡片上")
            return
        
        tool_name, supported_exts, open_func, view_attr = self._drop_tool_map[index]
        
        if not open_func:
            self._show_message(f"「{tool_name}」不支持文件拖放")
            return
        
        # 展开文件夹
        all_files = []
        for f in files:
            if f.is_dir():
                for item in f.iterdir():
                    if item.is_file():
                        all_files.append(item)
            else:
                all_files.append(f)
        
        if not all_files:
            self._show_message("未检测到有效文件")
            return
        
        # 检查文件类型
        if view_attr in ("project_stats", "dir_sync", "disk_analyzer"):
            valid_files = files
        elif supported_exts is True:
            # 接受任何文件
            valid_files = all_files
        else:
            valid_files = [f for f in all_files if f.suffix.lower() in supported_exts]
        
        if not valid_files:
            ext = all_files[0].suffix.lower() if all_files else ""
            self._show_message(f"「{tool_name}」不支持 {ext} 类型的文件")
            return
        
        # 打开对应工具并导入文件
        open_func()
        if self.current_sub_view and hasattr(self.current_sub_view, 'add_files'):
            self.current_sub_view.add_files(valid_files)
    
    def cleanup(self) -> None:
        """清理视图资源。
        
        当视图被切换走时调用，释放不需要的资源。
        """
        import gc
        # 清除回调引用，打破循环引用（如果有的话）
        if hasattr(self, 'on_back'):
            self.on_back = None
        # 清除 UI 内容
        self.content = None
        gc.collect()
