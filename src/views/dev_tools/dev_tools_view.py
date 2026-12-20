# -*- coding: utf-8 -*-
"""开发工具视图模块。

提供开发者工具相关功能的用户界面。
"""

from typing import Optional

import flet as ft
from components.workspace_ui import tool_grid, tool_grid_index
from utils.file_utils import wrap_dropzone

from components import FeatureCard
from constants import (
    NAVIGATION_RAIL_WIDTH,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_XLARGE,
)
from services import ConfigService, EncodingService
from views.dev_tools.encoding_convert_view import EncodingConvertView


class DevToolsView(ft.Container):
    """开发工具视图类。
    
    提供开发工具相关功能的用户界面，包括：
    - 编码转换
    - 代码格式化
    - Base64转图片
    """

    _keep_mounted: bool = True

    def is_isolated(self) -> bool:
        return True

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        encoding_service: EncodingService,
        parent_container: Optional[ft.Container] = None
    ) -> None:
        """初始化开发工具视图。
        
        Args:
            page: Flet页面对象
            config_service: 配置服务实例
            encoding_service: 编码服务实例
            parent_container: 父容器（用于视图切换）
        """
        super().__init__()
        self._page: ft.Page = page
        self._saved_page: ft.Page = page  # 保存页面引用
        self.config_service: ConfigService = config_service
        self.encoding_service: EncodingService = encoding_service
        self.parent_container: Optional[ft.Container] = parent_container
        self.expand: bool = True
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 创建子视图（延迟创建）
        self.encoding_convert_view: Optional[EncodingConvertView] = None
        self.base64_to_image_view: Optional[ft.Container] = None
        self.http_client_view: Optional[ft.Container] = None
        self.websocket_client_view: Optional[ft.Container] = None
        self.encoder_decoder_view: Optional[ft.Container] = None
        self.regex_tester_view: Optional[ft.Container] = None
        self.timestamp_tool_view: Optional[ft.Container] = None
        self.jwt_tool_view: Optional[ft.Container] = None
        self.uuid_generator_view: Optional[ft.Container] = None
        self.color_tool_view: Optional[ft.Container] = None
        self.markdown_viewer_view: Optional[ft.Container] = None
        self.dns_lookup_view: Optional[ft.Container] = None
        self.port_scanner_view: Optional[ft.Container] = None
        self.format_convert_view: Optional[ft.Container] = None
        self.text_diff_view: Optional[ft.Container] = None
        self.crypto_tool_view: Optional[ft.Container] = None
        self.sql_formatter_view: Optional[ft.Container] = None
        self.cron_tool_view: Optional[ft.Container] = None
        self.ssl_cert_view: Optional[ft.Container] = None
        self.subnet_calc_view: Optional[ft.Container] = None
        self.json_to_code_view: Optional[ft.Container] = None
        self.curl_convert_view: Optional[ft.Container] = None
        self.json_query_diff_view: Optional[ft.Container] = None
        self.csv_tool_view: Optional[ft.Container] = None
        self.url_parser_view: Optional[ft.Container] = None
        self.radix_calc_view: Optional[ft.Container] = None
        self.keygen_view: Optional[ft.Container] = None
        self.text_process_view: Optional[ft.Container] = None
        self.env_tool_view: Optional[ft.Container] = None
        self.mock_data_view: Optional[ft.Container] = None
        self.chmod_cheatsheet_view: Optional[ft.Container] = None
        self.port_process_view: Optional[ft.Container] = None
        self.sqlite_viewer_view: Optional[ft.Container] = None
        self.local_server_view: Optional[ft.Container] = None
        self.webhook_inspector_view: Optional[ft.Container] = None
        self.http_bench_view: Optional[ft.Container] = None
        self.totp_tool_view: Optional[ft.Container] = None
        self.docker_convert_view: Optional[ft.Container] = None
        self.config_gen_view: Optional[ft.Container] = None
        self.id_inspector_view: Optional[ft.Container] = None
        self.unicode_inspector_view: Optional[ft.Container] = None
        self.log_analyzer_view: Optional[ft.Container] = None
        self.web_css_tool_view: Optional[ft.Container] = None
        self.llm_token_view: Optional[ft.Container] = None
        self.reverse_proxy_view: Optional[ft.Container] = None
        self.openapi_mock_view: Optional[ft.Container] = None
        self.http_probe_view: Optional[ft.Container] = None
        self.hex_inspector_view: Optional[ft.Container] = None
        self.git_changelog_view: Optional[ft.Container] = None
        self.mermaid_table_view: Optional[ft.Container] = None
        self.remote_manager_view: Optional[ft.Container] = None
        self.cloud_dns_view: Optional[ft.Container] = None
        self.redis_manager_view: Optional[ft.Container] = None
        self.mcp_inspector_view: Optional[ft.Container] = None
        self.docker_panel_view: Optional[ft.Container] = None
        self.har_analyzer_view: Optional[ft.Container] = None
        self.mqtt_client_view: Optional[ft.Container] = None
        self.mtr_tool_view: Optional[ft.Container] = None
        self.github_accel_view: Optional[ft.Container] = None
        self.ftp_server_view: Optional[ft.Container] = None
        self.git_workbench_view: Optional[ft.Container] = None
        self.infra_config_tool_view: Optional[ft.Container] = None
        
        # 记录当前显示的视图（用于状态恢复）
        self.current_sub_view: Optional[ft.Container] = None
        # 记录当前子视图的类型（用于销毁）
        self.current_sub_view_type: Optional[str] = None
        
        # 创建UI组件
        self._build_ui()
    
    def _safe_page_update(self) -> None:
        """安全地更新页面。"""
        page = getattr(self, '_saved_page', self._page)
        if self.current_sub_view is not None and self.current_sub_view_type:
            try:
                from components.navigation_enhancements import decorate_tool_view
                decorate_tool_view(page, f"dev.{self.current_sub_view_type}", self.current_sub_view)
            except Exception:
                pass
        if page:
            page.update()
    
    def _hide_search_button(self) -> None:
        """隐藏主视图的搜索按钮（随随后的界面更新一起提交，避免重复整页 diff）。"""
        if hasattr(self._page, '_main_view'):
            self._page._main_view.hide_search_button(update=False)
    
    def _show_search_button(self) -> None:
        """显示主视图的搜索按钮（随随后的界面更新一起提交，避免重复整页 diff）。"""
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
                # 编码转换
                self._create_card(
                    icon=ft.Icons.TRANSFORM_ROUNDED,
                    title="编码转换",
                    description="检测和转换文件编码格式",
                    gradient_colors=("#667EEA", "#764BA2"),
                    on_click=self._open_encoding_convert,
                    tool_id="dev.encoding",
                ),
                # JSON 查看器
                self._create_card(
                    icon=ft.Icons.DATA_OBJECT,
                    title="JSON 查看器",
                    description="格式化并以树形结构查看 JSON",
                    gradient_colors=("#FA8BFF", "#2BD2FF"),
                    on_click=self._open_json_viewer,
                    tool_id="dev.json_viewer",
                ),
                # Base64转图片
                self._create_card(
                    icon=ft.Icons.IMAGE_OUTLINED,
                    title="Base64转图片",
                    description="Base64转图片，自动识别格式",
                    gradient_colors=("#4FACFE", "#00F2FE"),
                    on_click=self._open_base64_to_image,
                    tool_id="dev.base64_to_image",
                ),
                # HTTP 客户端
                self._create_card(
                    icon=ft.Icons.HTTP,
                    title="HTTP 客户端",
                    description="发送 HTTP 请求，测试 API 接口",
                    gradient_colors=("#F093FB", "#F5576C"),
                    on_click=self._open_http_client,
                    tool_id="dev.http_client",
                ),
                # WebSocket 客户端
                self._create_card(
                    icon=ft.Icons.CABLE,
                    title="WebSocket 客户端",
                    description="连接 WebSocket，实时收发消息",
                    gradient_colors=("#A8EDEA", "#FED6E3"),
                    on_click=self._open_websocket_client,
                    tool_id="dev.websocket_client",
                ),
                # 编码/解码工具
                self._create_card(
                    icon=ft.Icons.LOCK_OPEN,
                    title="编码/解码",
                    description="Base64、URL、HTML、Unicode 编解码",
                    gradient_colors=("#FFD89B", "#19547B"),
                    on_click=self._open_encoder_decoder,
                    tool_id="dev.encoder_decoder",
                ),
                # 正则表达式测试器
                self._create_card(
                    icon=ft.Icons.PATTERN,
                    title="正则表达式测试器",
                    description="实时测试正则表达式，可视化匹配结果",
                    gradient_colors=("#FC466B", "#3F5EFB"),
                    on_click=self._open_regex_tester,
                    tool_id="dev.regex_tester",
                ),
                # 时间工具
                self._create_card(
                    icon=ft.Icons.ACCESS_TIME,
                    title="时间工具",
                    description="时间戳转换、时间计算、格式转换",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=self._open_timestamp_tool,
                    tool_id="dev.timestamp_tool",
                ),
                # JWT 工具
                self._create_card(
                    icon=ft.Icons.KEY,
                    title="JWT 工具",
                    description="解析 JWT Token，查看头部和载荷",
                    gradient_colors=("#00C9FF", "#92FE9D"),
                    on_click=self._open_jwt_tool,
                    tool_id="dev.jwt_tool",
                ),
                # UUID 生成器
                self._create_card(
                    icon=ft.Icons.FINGERPRINT,
                    title="UUID/随机数生成器",
                    description="生成 UUID、随机字符串、随机密码",
                    gradient_colors=("#F857A6", "#FF5858"),
                    on_click=self._open_uuid_generator,
                    tool_id="dev.uuid_generator",
                ),
                # 颜色工具
                self._create_card(
                    icon=ft.Icons.PALETTE,
                    title="颜色工具",
                    description="颜色格式转换、图片取色器、调色板",
                    gradient_colors=("#FF9A9E", "#FAD0C4"),
                    on_click=self._open_color_tool,
                    tool_id="dev.color_tool",
                ),
                # Markdown 编辑器
                self._create_card(
                    icon=ft.Icons.DESCRIPTION,
                    title="Markdown 编辑器",
                    description="编辑 Markdown，实时预览，导出 HTML",
                    gradient_colors=("#A8CABA", "#5D4E6D"),
                    on_click=self._open_markdown_viewer,
                    tool_id="dev.markdown_viewer",
                ),
                # DNS 查询
                self._create_card(
                    icon=ft.Icons.DNS,
                    title="DNS 查询",
                    description="多种记录类型、反向查询、批量查询、指定服务器",
                    gradient_colors=("#4CA1AF", "#C4E0E5"),
                    on_click=self._open_dns_lookup,
                    tool_id="dev.dns_lookup",
                ),
                # 端口扫描
                self._create_card(
                    icon=ft.Icons.ROUTER,
                    title="端口扫描",
                    description="端口检测、批量端口、常用端口、范围扫描",
                    gradient_colors=("#FC466B", "#3F5EFB"),
                    on_click=self._open_port_scanner,
                    tool_id="dev.port_scanner",
                ),
                # 数据格式转换
                self._create_card(
                    icon=ft.Icons.SWAP_HORIZ,
                    title="数据格式转换",
                    description="JSON、YAML、XML、TOML 互转",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=self._open_format_convert,
                    tool_id="dev.format_convert",
                ),
                # 文本对比
                self._create_card(
                    icon=ft.Icons.COMPARE,
                    title="文本对比",
                    description="左右分栏、高亮显示差异",
                    gradient_colors=("#3A7BD5", "#00D2FF"),
                    on_click=self._open_text_diff,
                    tool_id="dev.text_diff",
                ),
                # 加解密工具
                self._create_card(
                    icon=ft.Icons.SECURITY,
                    title="加解密工具",
                    description="AES, DES, RC4, MD5, SHA 等",
                    gradient_colors=("#2C3E50", "#4CA1AF"),
                    on_click=self._open_crypto_tool,
                    tool_id="dev.crypto_tool",
                ),
                # SQL 格式化
                self._create_card(
                    icon=ft.Icons.CODE,
                    title="SQL 格式化",
                    description="格式化/压缩 SQL，支持多种方言",
                    gradient_colors=("#1FA2FF", "#12D8FA"),
                    on_click=self._open_sql_formatter,
                    tool_id="dev.sql_formatter",
                ),
                # Cron 表达式工具
                self._create_card(
                    icon=ft.Icons.SCHEDULE,
                    title="Cron 表达式",
                    description="解析 Cron 表达式，预测执行时间",
                    gradient_colors=("#A770EF", "#CF8BF3"),
                    on_click=self._open_cron_tool,
                    tool_id="dev.cron_tool",
                ),
                # SSL/TLS 证书解析
                self._create_card(
                    icon=ft.Icons.VERIFIED_USER,
                    title="SSL 证书",
                    description="在线域名证书检测与本地 PEM/CRT 解析",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=self._open_ssl_cert,
                    tool_id="dev.ssl_cert",
                ),
                # IP / CIDR 子网计算器
                self._create_card(
                    icon=ft.Icons.LAN,
                    title="子网计算",
                    description="网段计算、子网划分与 IP 归属检测",
                    gradient_colors=("#3A7BD5", "#00D2FF"),
                    on_click=self._open_subnet_calc,
                    tool_id="dev.subnet_calc",
                ),
                # JSON 转代码模型
                self._create_card(
                    icon=ft.Icons.INTEGRATION_INSTRUCTIONS,
                    title="JSON 转代码",
                    description="生成 TypeScript / Python / Go / Java 模型",
                    gradient_colors=("#667EEA", "#764BA2"),
                    on_click=self._open_json_to_code,
                    tool_id="dev.json_to_code",
                ),
                # cURL 转代码
                self._create_card(
                    icon=ft.Icons.TERMINAL,
                    title="cURL 转代码",
                    description="cURL 命令转为 httpx / requests / fetch / Go",
                    gradient_colors=("#F093FB", "#F5576C"),
                    on_click=self._open_curl_convert,
                    tool_id="dev.curl_convert",
                ),
                # JSON 查询 / 对比 / Schema
                self._create_card(
                    icon=ft.Icons.MANAGE_SEARCH,
                    title="JSON 对比",
                    description="JSONPath 查询、结构语义对比、扁平化与 Schema 生成",
                    gradient_colors=("#4FACFE", "#00F2FE"),
                    on_click=self._open_json_query_diff,
                    tool_id="dev.json_query_diff",
                ),
                # CSV / 表格数据转换
                self._create_card(
                    icon=ft.Icons.TABLE_CHART,
                    title="CSV 表格",
                    description="CSV/TSV/JSON/Markdown/SQL 互转、去重与排序",
                    gradient_colors=("#43E97B", "#38F9D7"),
                    on_click=self._open_csv_tool,
                    tool_id="dev.csv_tool",
                ),
                # URL 解析与构造器
                self._create_card(
                    icon=ft.Icons.LINK,
                    title="URL 解析",
                    description="拆解 URL 组件与可视化编辑 Query 参数重组",
                    gradient_colors=("#FA709A", "#FEE140"),
                    on_click=self._open_url_parser,
                    tool_id="dev.url_parser",
                ),
                # 进制转换与位运算
                self._create_card(
                    icon=ft.Icons.CALCULATE,
                    title="进制转换",
                    description="2/8/10/16/Base32/58/62、位运算、IEEE-754与存储换算",
                    gradient_colors=("#30CFD0", "#330867"),
                    on_click=self._open_radix_calc,
                    tool_id="dev.radix_calc",
                ),
                # SSH / RSA 密钥与签名
                self._create_card(
                    icon=ft.Icons.VPN_KEY,
                    title="密钥生成",
                    description="生成 Ed25519/RSA/ECDSA 密钥、指纹、HMAC 与自签证书",
                    gradient_colors=("#2C3E50", "#4CA1AF"),
                    on_click=self._open_keygen,
                    tool_id="dev.keygen",
                ),
                # 文本处理与命名转换
                self._create_card(
                    icon=ft.Icons.TEXT_FIELDS,
                    title="文本处理",
                    description="行去重排序/合并统计及 camelCase/snake_case 批量转换",
                    gradient_colors=("#FF9A9E", "#FAD0C4"),
                    on_click=self._open_text_process,
                    tool_id="dev.text_process",
                ),
                # .env / Properties 工具
                self._create_card(
                    icon=ft.Icons.TUNE,
                    title=".env 工具",
                    description=".env/Properties/JSON/YAML 互转、对比与敏感值脱敏",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=self._open_env_tool,
                    tool_id="dev.env_tool",
                ),
                # Mock 测试数据生成
                self._create_card(
                    icon=ft.Icons.AUTO_AWESOME,
                    title="Mock 数据",
                    description="按规则批量生成测试用户/订单/日志数据 (JSON/CSV/SQL)",
                    gradient_colors=("#A770EF", "#CF8BF3"),
                    on_click=self._open_mock_data,
                    tool_id="dev.mock_data",
                ),
                # Linux 权限与开发速查
                self._create_card(
                    icon=ft.Icons.ADMIN_PANEL_SETTINGS,
                    title="权限速查",
                    description="chmod 权限计算与 HTTP 状态码 / MIME / 正则速查表",
                    gradient_colors=("#F7971E", "#FFD200"),
                    on_click=self._open_chmod_cheatsheet,
                    tool_id="dev.chmod_cheatsheet",
                ),
                # 本机端口占用与进程
                self._create_card(
                    icon=ft.Icons.MEMORY,
                    title="端口进程",
                    description="查看本机 TCP/UDP 端口占用 PID、命令行与资源快照",
                    gradient_colors=("#FC466B", "#3F5EFB"),
                    on_click=self._open_port_process,
                    tool_id="dev.port_process",
                ),
                # 统一数据库管理 (MySQL / PostgreSQL / SQLite)
                self._create_card(
                    icon=ft.Icons.STORAGE,
                    title="数据库管理",
                    description="连接 MySQL / PostgreSQL / SQLite 看表、查数与结构 DDL",
                    gradient_colors=("#2193b0", "#6dd5ed"),
                    on_click=self._open_sqlite_viewer,
                    tool_id="dev.sqlite_viewer",
                ),
                # 局域网静态文件服务器
                self._create_card(
                    icon=ft.Icons.WIFI_TETHERING,
                    title="静态服务器",
                    description="一键启动本地 HTTP 共享目录，支持 CORS 与扫码访问",
                    gradient_colors=("#43cea2", "#185a9d"),
                    on_click=self._open_local_server,
                    tool_id="dev.local_server",
                ),
                # 本地 Webhook 抓包器
                self._create_card(
                    icon=ft.Icons.CELL_TOWER,
                    title="Webhook 抓包",
                    description="本地 RequestBin，实时抓取 HTTP 回调并自定义 Mock 响应",
                    gradient_colors=("#FF512F", "#DD2476"),
                    on_click=self._open_webhook_inspector,
                    tool_id="dev.webhook_inspector",
                ),
                # HTTP 接口压测器
                self._create_card(
                    icon=ft.Icons.SPEED,
                    title="HTTP 压测",
                    description="并发基准压测，输出 QPS 与 P50/P90/P95/P99 延迟",
                    gradient_colors=("#F093FB", "#F5576C"),
                    on_click=self._open_http_bench,
                    tool_id="dev.http_bench",
                ),
                # 2FA / TOTP 验证码工具
                self._create_card(
                    icon=ft.Icons.PHONELINK_LOCK,
                    title="TOTP 验证码",
                    description="实时生成动态验证码、解析 otpauth:// 与生成绑定二维码",
                    gradient_colors=("#00C9FF", "#92FE9D"),
                    on_click=self._open_totp_tool,
                    tool_id="dev.totp_tool",
                ),
                # Docker Run <-> Compose 互转
                self._create_card(
                    icon=ft.Icons.VIEW_IN_AR,
                    title="Docker 转换",
                    description="docker run 命令与 docker-compose.yml 双向互转",
                    gradient_colors=("#3A7BD5", "#00D2FF"),
                    on_click=self._open_docker_convert,
                    tool_id="dev.docker_convert",
                ),
                # Nginx / .gitignore 配置生成
                self._create_card(
                    icon=ft.Icons.SETTINGS_APPLICATIONS,
                    title="配置生成",
                    description="可视化生成 Nginx 反代/HTTPS、.gitignore、.editorconfig",
                    gradient_colors=("#56ab2f", "#a8e063"),
                    on_click=self._open_config_gen,
                    tool_id="dev.config_gen",
                ),
                # ID 生成与反解器
                self._create_card(
                    icon=ft.Icons.BADGE,
                    title="ID 工具",
                    description="UUID v7 / ULID / Snowflake / ObjectId 生成与时间戳反解",
                    gradient_colors=("#667EEA", "#764BA2"),
                    on_click=self._open_id_inspector,
                    tool_id="dev.id_inspector",
                ),
                # Unicode 与隐形字符检测
                self._create_card(
                    icon=ft.Icons.FIND_IN_PAGE,
                    title="Unicode 检测",
                    description="逐字符查看码点与字节，清除零宽字符与全角标点问题",
                    gradient_colors=("#FF7E5F", "#FEB47B"),
                    on_click=self._open_unicode_inspector,
                    tool_id="dev.unicode_inspector",
                ),
                # 日志分析与过滤工具
                self._create_card(
                    icon=ft.Icons.ARTICLE,
                    title="日志分析",
                    description=".log/.jsonl 级别统计、正则过滤、报错聚合与字段展开",
                    gradient_colors=("#2C3E50", "#4CA1AF"),
                    on_click=self._open_log_analyzer,
                    tool_id="dev.log_analyzer",
                ),
                # HTML/CSS/JS 压缩与 CSS 生成
                self._create_card(
                    icon=ft.Icons.STYLE,
                    title="前端工具",
                    description="前端代码压缩格式化、HTML 提纯及毛玻璃/渐变/阴影生成",
                    gradient_colors=("#A770EF", "#CF8BF3"),
                    on_click=self._open_web_css_tool,
                    tool_id="dev.web_css_tool",
                ),
                # LLM Token 计数与 RAG 工坊
                self._create_card(
                    icon=ft.Icons.AUTO_AWESOME,
                    title="Token 工具",
                    description="离线估算多模型 Token 与费用、RAG 切片、Prompt 模板与对比",
                    gradient_colors=("#667EEA", "#764BA2"),
                    on_click=self._open_llm_token,
                    tool_id="dev.llm_token",
                ),
                # HTTP 反向代理与抓包重放
                self._create_card(
                    icon=ft.Icons.SWAP_HORIZ,
                    title="HTTP 代理",
                    description="本地代理转发上游 API，实时抓取请求响应并重放导出 cURL",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=self._open_reverse_proxy,
                    tool_id="dev.reverse_proxy",
                ),
                # OpenAPI 阅读与 Mock 服务
                self._create_card(
                    icon=ft.Icons.API,
                    title="OpenAPI Mock",
                    description="解析 OpenAPI/Swagger 生成 TS/Python 客户端并起本地 Mock 服务",
                    gradient_colors=("#4FACFE", "#00F2FE"),
                    on_click=self._open_openapi_mock,
                    tool_id="dev.openapi_mock",
                ),
                # HTTP 链路耗时与安全头审计
                self._create_card(
                    icon=ft.Icons.NETWORK_CHECK,
                    title="HTTP 诊断",
                    description="DNS/TCP/TLS/TTFB 瀑布耗时剖析、安全响应头评级与批量巡检",
                    gradient_colors=("#FF512F", "#DD2476"),
                    on_click=self._open_http_probe,
                    tool_id="dev.http_probe",
                ),
                # Hex 十六进制与文件魔数剖析
                self._create_card(
                    icon=ft.Icons.MEMORY,
                    title="Hex 查看器",
                    description="Offset/Hex/ASCII 视图、文件头魔数识别、字节搜索与数值解码",
                    gradient_colors=("#2C3E50", "#4CA1AF"),
                    on_click=self._open_hex_inspector,
                    tool_id="dev.hex_inspector",
                ),
                # Git 仓库分析与 Changelog
                self._create_card(
                    icon=ft.Icons.ACCOUNT_TREE,
                    title="Git 日志",
                    description="按规范提交生成 CHANGELOG.md、贡献者统计与 Patch 补丁剖析",
                    gradient_colors=("#F093FB", "#F5576C"),
                    on_click=self._open_git_changelog,
                    tool_id="dev.git_changelog",
                ),
                # Mermaid 图表与表格工坊
                self._create_card(
                    icon=ft.Icons.SCHEMA,
                    title="Mermaid 表格",
                    description="SQL DDL/JSON 生成 Mermaid ER/类图，多格式表格与 HTML→MD",
                    gradient_colors=("#56AB2F", "#A8E063"),
                    on_click=self._open_mermaid_table,
                    tool_id="dev.mermaid_table",
                ),
                # 远程连接管理 (SSH / FTP / RDP / VNC / IPMI / Serial)
                self._create_card(
                    icon=ft.Icons.SETTINGS_REMOTE,
                    title="远程连接",
                    description="统一管理 SSH / FTP / RDP / VNC / IPMI / 串口终端与调试",
                    gradient_colors=("#2B5876", "#4E4376"),
                    on_click=self._open_remote_manager,
                    tool_id="dev.remote_manager",
                ),
                # 多云 DNS 解析管理
                self._create_card(
                    icon=ft.Icons.DNS,
                    title="多云 DNS",
                    description="统一管理 Cloudflare/阿里云/腾讯云/华为云/Porkbun DNS 与 DDNS",
                    gradient_colors=("#00B4DB", "#0083B0"),
                    on_click=self._open_cloud_dns,
                    tool_id="dev.cloud_dns",
                ),
                # Redis 可视化管理
                self._create_card(
                    icon=ft.Icons.MEMORY,
                    title="Redis 管理",
                    description="SCAN 浏览 Key 前缀树与 TTL，可视化读写五大数据结构",
                    gradient_colors=("#DC2424", "#4A569D"),
                    on_click=self._open_redis_manager,
                    tool_id="dev.redis_manager",
                ),
                # MCP 调试台
                self._create_card(
                    icon=ft.Icons.HUB_OUTLINED,
                    title="MCP 调试台",
                    description="探测 HTTP/Stdio/SSE MCP 服务，动态表单调用 Tool 与追踪报文",
                    gradient_colors=("#7F00FF", "#E100FF"),
                    on_click=self._open_mcp_inspector,
                    tool_id="dev.mcp_inspector",
                ),
                # Docker 面板
                self._create_card(
                    icon=ft.Icons.VIEW_IN_AR_OUTLINED,
                    title="Docker 面板",
                    description="自动探测本机 Docker/OrbStack，容器启停、状态与实时日志流",
                    gradient_colors=("#0072FF", "#00C6FF"),
                    on_click=self._open_docker_panel,
                    tool_id="dev.docker_panel",
                ),
                # HAR 抓包分析器
                self._create_card(
                    icon=ft.Icons.WATERFALL_CHART,
                    title="HAR 分析",
                    description="解析浏览器 .har 瀑布流、慢请求耗时拆解、cURL 还原与脱敏导出",
                    gradient_colors=("#F7971E", "#FFD200"),
                    on_click=self._open_har_analyzer,
                    tool_id="dev.har_analyzer",
                ),
                # MQTT 实时客户端
                self._create_card(
                    icon=ft.Icons.SENSORS,
                    title="MQTT 客户端",
                    description="MQTT 3.1.1 实时双向调试，支持通配符订阅、QoS 发布与循环模拟",
                    gradient_colors=("#11998E", "#38EF7D"),
                    on_click=self._open_mqtt_client,
                    tool_id="dev.mqtt_client",
                ),
                # MTR 路由追踪与丢包诊断
                self._create_card(
                    icon=ft.Icons.ALT_ROUTE,
                    title="MTR 路由追踪",
                    description="逐跳路由追踪 + 持续并发 Ping/TCP 统计，定位真实丢包与抖动跳点",
                    gradient_colors=("#3A7BD5", "#00D2FF"),
                    on_click=self._open_mtr_tool,
                    tool_id="dev.mtr_tool",
                ),
                # GitHub 智能加速
                self._create_card(
                    icon=ft.Icons.ROCKET_LAUNCH_OUTLINED,
                    title="GitHub 加速",
                    description="常驻后台免证书 DoH+TLS 直连代理、全域名优选 Hosts 与一键 Git 加速",
                    gradient_colors=("#24292E", "#0366D6"),
                    on_click=self._open_github_accel,
                    tool_id="dev.github_accel",
                ),
                # 本地常驻 FTP / TFTP 服务器
                self._create_card(
                    icon=ft.Icons.FOLDER_SHARED_OUTLINED,
                    title="FTP / TFTP 服务",
                    description="一键托管本地目录为常驻 FTP 与 TFTP (UDP 固件刷机) 服务器",
                    gradient_colors=("#0F766E", "#14B8A6"),
                    on_click=self._open_ftp_server,
                    tool_id="dev.ftp_server",
                ),
                # Git 可视化工作台
                self._create_card(
                    icon=ft.Icons.MERGE_TYPE_ROUNDED,
                    title="Git 工作台",
                    description="分支切换、暂存提交、可视化 Diff、Stash 与 AI Commit 建议",
                    gradient_colors=("#F1502F", "#6E5494"),
                    on_click=self._open_git_workbench,
                    tool_id="dev.git_workbench",
                ),
                # Nginx / Docker Compose 检查与生成
                self._create_card(
                    icon=ft.Icons.SETTINGS_ETHERNET_ROUNDED,
                    title="Nginx / Compose 工具",
                    description="模板生成、语法/端口冲突/安全头体检与路由拓扑可视化",
                    gradient_colors=("#009639", "#2496ED"),
                    on_click=self._open_infra_config_tool,
                    tool_id="dev.infra_config_tool",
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
                category_key="dev",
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
            "dev",
            on_filter_change=_on_filter,
            total_count=len(feature_cards.controls),
            supports_compact_families=True,
            config_service=self.config_service,
        )
        if self._filter_bar.compact_families:
            vis, tot = apply_category_grid_filter(
                self._feature_grid,
                category_key="dev",
                subgroup="all",
                query="",
                compact_families=True,
            )
            self._filter_bar.set_match_count(vis, tot)
        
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
        
        # 拖放工具映射：(工具名, 支持的扩展名集合, 打开方法, 视图属性名)
        # 顺序必须与上面 feature_cards 中的卡片顺序一致
        _text_exts = {'.txt', '.log', '.ini', '.cfg', '.conf', '.properties'}
        _json_exts = {'.json'}
        _md_exts = {'.md', '.markdown', '.mdown', '.mkd'}
        _data_exts = {'.json', '.yaml', '.yml', '.xml', '.toml'}
        _sql_exts = {'.sql'}
        _base64_exts = {'.txt', '.base64', '.b64', '.text'}
        _image_exts = {'.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp'}
        _any_file = set()  # 空集合表示接受任意文件类型（编码转换）
        
        self._drop_tool_map = [
            ("编码转换", _any_file, self._open_encoding_convert, "encoding_convert_view", True),  # True 表示接受任意文件
            ("JSON 查看器", _json_exts, self._open_json_viewer, "json_viewer_view", False),
            ("Base64转图片", _base64_exts, self._open_base64_to_image, "base64_to_image_view", False),
            ("HTTP 客户端", set(), None, None, False),
            ("WebSocket 客户端", set(), None, None, False),
            ("编码/解码", set(), None, None, False),
            ("正则表达式测试器", set(), None, None, False),
            ("时间工具", set(), None, None, False),
            ("JWT 工具", set(), None, None, False),
            ("UUID/随机数生成器", set(), None, None, False),
            ("颜色工具", _image_exts, self._open_color_tool, "color_tool_view", False),
            ("Markdown 编辑器", _md_exts, self._open_markdown_viewer, "markdown_viewer_view", False),
            ("DNS 查询", set(), None, None, False),
            ("端口扫描", set(), None, None, False),
            ("数据格式转换", _data_exts, self._open_format_convert, "format_convert_view", False),
            ("文本对比", _text_exts | _json_exts | _md_exts | _data_exts | _sql_exts, self._open_text_diff, "text_diff_view", False),
            ("加解密工具", set(), None, None, False),
            ("SQL 格式化", _sql_exts, self._open_sql_formatter, "sql_formatter_view", False),
            ("Cron 表达式", set(), None, None, False),
            ("SSL/TLS 证书解析", {'.pem', '.crt', '.cer'}, self._open_ssl_cert, "ssl_cert_view", False),
            ("IP / CIDR 子网计算", set(), None, None, False),
            ("JSON 转代码模型", _json_exts, self._open_json_to_code, "json_to_code_view", False),
            ("cURL 转代码", set(), None, None, False),
            ("JSON 查询 / 对比 / Schema", _json_exts, self._open_json_query_diff, "json_query_diff_view", False),
            ("CSV / 表格数据转换", {'.csv', '.tsv', '.json', '.md'}, self._open_csv_tool, "csv_tool_view", False),
            ("URL 解析与构造器", set(), None, None, False),
            ("进制转换与位运算", set(), None, None, False),
            ("SSH / RSA 密钥与签名", {'.pem', '.pub', '.key', '.crt'}, self._open_keygen, "keygen_view", False),
            ("文本处理与命名转换", _text_exts | _json_exts | _md_exts | {'.csv', '.py', '.ts', '.js'}, self._open_text_process, "text_process_view", False),
            (".env / Properties 工具", {'.env', '.properties', '.json', '.yaml', '.yml', '.ini', '.txt'}, self._open_env_tool, "env_tool_view", False),
            ("Mock 测试数据生成", set(), None, None, False),
            ("Linux 权限与开发速查", set(), None, None, False),
            ("本机端口占用与进程", set(), None, None, False),
            ("数据库管理", {'.db', '.sqlite', '.sqlite3'}, self._open_sqlite_viewer, "sqlite_viewer_view", False),
            ("局域网静态文件服务器", _any_file, self._open_local_server, "local_server_view", True),
            ("本地 Webhook 抓包器", set(), None, None, False),
            ("HTTP 接口压测器", set(), None, None, False),
            ("2FA / TOTP 验证码", set(), None, None, False),
            ("Docker Run ↔ Compose", {'.yml', '.yaml', '.sh', '.txt'}, self._open_docker_convert, "docker_convert_view", False),
            ("Nginx / .gitignore 生成", set(), None, None, False),
            ("ID 生成与反解器", set(), None, None, False),
            ("Unicode 与隐形字符检测", set(), None, None, False),
            ("日志分析与过滤工具", {'.log', '.txt', '.jsonl', '.ndjson'}, self._open_log_analyzer, "log_analyzer_view", False),
            ("HTML/CSS/JS 与 CSS 生成", {'.html', '.htm', '.css', '.js'}, self._open_web_css_tool, "web_css_tool_view", False),
            ("LLM Token 与 RAG 工坊", _text_exts | _md_exts | _json_exts | {'.py'}, self._open_llm_token, "llm_token_view", False),
            ("HTTP 反向代理与抓包重放", set(), None, None, False),
            ("OpenAPI 阅读与 Mock 服务", {'.yaml', '.yml', '.json'}, self._open_openapi_mock, "openapi_mock_view", False),
            ("HTTP 链路耗时与安全头审计", set(), None, None, False),
            ("Hex 十六进制与魔数剖析", _any_file, self._open_hex_inspector, "hex_inspector_view", True),
            ("Git 仓库分析与 Changelog", _any_file, self._open_git_changelog, "git_changelog_view", True),
            ("Mermaid 图表与表格工坊", _sql_exts | _json_exts | _md_exts | {'.html', '.csv', '.tsv'}, self._open_mermaid_table, "mermaid_table_view", False),
            ("远程连接管理", {'.rdp'}, self._open_remote_manager, "remote_manager_view", False),
            ("多云 DNS 解析管理", {'.zone', '.txt'}, self._open_cloud_dns, "cloud_dns_view", False),
            ("Redis 管理", set(), None, None, False),
            ("MCP 调试台", set(), None, None, False),
            ("Docker 面板", set(), None, None, False),
            ("HAR 分析", {'.har', '.json'}, self._open_har_analyzer, "har_analyzer_view", False),
            ("MQTT 客户端", set(), None, None, False),
            ("MTR 路由追踪", set(), None, None, False),
            ("GitHub 加速", set(), None, None, False),
            ("FTP / TFTP 服务", _any_file, self._open_ftp_server, "ftp_server_view", True),
            ("Git 工作台", _any_file, self._open_git_workbench, "git_workbench_view", True),
            ("Nginx / Compose 工具", {'.conf', '.yaml', '.yml', '.txt'}, self._open_infra_config_tool, "infra_config_tool_view", False),
        ]
        
        # 卡片布局参数
        self._content_padding = PADDING_MEDIUM
        self._scroll_offset_y = 0
    
    def _open_encoding_convert(self, e: ft.ControlEvent) -> None:
        """打开编码转换。"""
        # 隐藏搜索按钮
        self._hide_search_button()
        
        if self.encoding_convert_view is None:
            self.encoding_convert_view = EncodingConvertView(
                self._saved_page,
                self.config_service,
                self.encoding_service,
                on_back=self._back_to_main
            )
        
        # 切换到编码转换视图
        if self.parent_container:
            self.current_sub_view = self.encoding_convert_view
            self.current_sub_view_type = "encoding_convert"
            self.parent_container.content = self.encoding_convert_view
        self._safe_page_update()
    
    def _open_json_viewer(self, e: ft.ControlEvent) -> None:
        """打开 JSON 查看器。"""
        # 隐藏搜索按钮
        self._hide_search_button()
        
        from views.dev_tools.json_viewer_view import JsonViewerView
        
        json_viewer = JsonViewerView(
            self._saved_page,
            self.config_service,
            on_back=self._back_to_main
        )
        
        # 切换到 JSON 查看器视图
        if self.parent_container:
            self.current_sub_view = json_viewer
            self.current_sub_view_type = "json_viewer"
            self.parent_container.content = json_viewer
        self._safe_page_update()
    
    def _open_base64_to_image(self, e: ft.ControlEvent) -> None:
        """打开Base64转图片。"""
        # 隐藏搜索按钮
        self._hide_search_button()
        
        if self.base64_to_image_view is None:
            from views.dev_tools.base64_to_image_view import Base64ToImageView
            self.base64_to_image_view = Base64ToImageView(
                self._saved_page,
                self.config_service,
                on_back=self._back_to_main
            )
        
        # 切换到Base64转图片视图
        if self.parent_container:
            self.current_sub_view = self.base64_to_image_view
            self.current_sub_view_type = "base64_to_image"
            self.parent_container.content = self.base64_to_image_view
        self._safe_page_update()
    
    def _open_http_client(self, e: ft.ControlEvent) -> None:
        """打开 HTTP 客户端。"""
        # 隐藏搜索按钮
        self._hide_search_button()
        
        if self.http_client_view is None:
            from views.dev_tools.http_client_view import HttpClientView
            self.http_client_view = HttpClientView(
                self._saved_page,
                self.config_service,
                on_back=self._back_to_main
            )
        
        # 切换到 HTTP 客户端视图
        if self.parent_container:
            self.current_sub_view = self.http_client_view
            self.current_sub_view_type = "http_client"
            self.parent_container.content = self.http_client_view
        self._safe_page_update()
    
    def _open_websocket_client(self, e: ft.ControlEvent) -> None:
        """打开 WebSocket 客户端。"""
        # 隐藏搜索按钮
        self._hide_search_button()
        
        if self.websocket_client_view is None:
            from views.dev_tools.websocket_client_view import WebSocketClientView
            self.websocket_client_view = WebSocketClientView(
                self._saved_page,
                self.config_service,
                on_back=self._back_to_main
            )
        
        # 切换到 WebSocket 客户端视图
        if self.parent_container:
            self.current_sub_view = self.websocket_client_view
            self.current_sub_view_type = "websocket_client"
            self.parent_container.content = self.websocket_client_view
        self._safe_page_update()
    
    def _open_encoder_decoder(self, e: ft.ControlEvent) -> None:
        """打开编码/解码工具。"""
        # 隐藏搜索按钮
        self._hide_search_button()
        
        if self.encoder_decoder_view is None:
            from views.dev_tools.encoder_decoder_view import EncoderDecoderView
            self.encoder_decoder_view = EncoderDecoderView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        # 切换到编码/解码工具视图
        if self.parent_container:
            self.current_sub_view = self.encoder_decoder_view
            self.current_sub_view_type = "encoder_decoder"
            self.parent_container.content = self.encoder_decoder_view
        self._safe_page_update()
    
    def _open_regex_tester(self, e: ft.ControlEvent) -> None:
        """打开正则表达式测试器。"""
        # 隐藏搜索按钮
        self._hide_search_button()
        
        if self.regex_tester_view is None:
            from views.dev_tools.regex_tester_view import RegexTesterView
            self.regex_tester_view = RegexTesterView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        # 切换到正则表达式测试器视图
        if self.parent_container:
            self.current_sub_view = self.regex_tester_view
            self.current_sub_view_type = "regex_tester"
            self.parent_container.content = self.regex_tester_view
        self._safe_page_update()
    
    def _open_timestamp_tool(self, e: ft.ControlEvent) -> None:
        """打开时间工具。"""
        # 隐藏搜索按钮
        self._hide_search_button()
        
        if self.timestamp_tool_view is None:
            from views.dev_tools.timestamp_tool_view import TimestampToolView
            self.timestamp_tool_view = TimestampToolView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        # 切换到时间工具视图
        if self.parent_container:
            self.current_sub_view = self.timestamp_tool_view
            self.current_sub_view_type = "timestamp_tool"
            self.parent_container.content = self.timestamp_tool_view
        self._safe_page_update()
    
    def _open_jwt_tool(self, e: ft.ControlEvent) -> None:
        """打开 JWT 工具。"""
        self._hide_search_button()
        
        if self.jwt_tool_view is None:
            from views.dev_tools.jwt_tool_view import JwtToolView
            self.jwt_tool_view = JwtToolView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.jwt_tool_view
            self.current_sub_view_type = "jwt_tool"
            self.parent_container.content = self.jwt_tool_view
        self._safe_page_update()
    
    def _open_uuid_generator(self, e: ft.ControlEvent) -> None:
        """打开 UUID 生成器。"""
        self._hide_search_button()
        
        if self.uuid_generator_view is None:
            from views.dev_tools.uuid_generator_view import UuidGeneratorView
            self.uuid_generator_view = UuidGeneratorView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.uuid_generator_view
            self.current_sub_view_type = "uuid_generator"
            self.parent_container.content = self.uuid_generator_view
        self._safe_page_update()
    
    def _open_color_tool(self, e: ft.ControlEvent) -> None:
        """打开颜色工具。"""
        self._hide_search_button()
        
        if self.color_tool_view is None:
            from views.dev_tools.color_tool_view import ColorToolView
            self.color_tool_view = ColorToolView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.color_tool_view
            self.current_sub_view_type = "color_tool"
            self.parent_container.content = self.color_tool_view
        self._safe_page_update()
    
    def _open_markdown_viewer(self, e: ft.ControlEvent) -> None:
        """打开 Markdown 编辑器。"""
        self._hide_search_button()
        
        if self.markdown_viewer_view is None:
            from views.dev_tools.markdown_viewer_view import MarkdownViewerView
            self.markdown_viewer_view = MarkdownViewerView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.markdown_viewer_view
            self.current_sub_view_type = "markdown_viewer"
            self.parent_container.content = self.markdown_viewer_view
        self._safe_page_update()
    
    def _open_dns_lookup(self, e: ft.ControlEvent) -> None:
        """打开 DNS 查询工具。"""
        self._hide_search_button()
        
        if self.dns_lookup_view is None:
            from views.dev_tools.dns_lookup_view import DnsLookupView
            self.dns_lookup_view = DnsLookupView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.dns_lookup_view
            self.current_sub_view_type = "dns_lookup"
            self.parent_container.content = self.dns_lookup_view
        self._safe_page_update()
    
    def _open_port_scanner(self, e: ft.ControlEvent) -> None:
        """打开端口扫描工具。"""
        self._hide_search_button()
        
        if self.port_scanner_view is None:
            from views.dev_tools.port_scanner_view import PortScannerView
            self.port_scanner_view = PortScannerView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.port_scanner_view
            self.current_sub_view_type = "port_scanner"
            self.parent_container.content = self.port_scanner_view
        self._safe_page_update()

    def _open_format_convert(self, e: ft.ControlEvent) -> None:
        """打开数据格式转换工具。"""
        self._hide_search_button()
        
        if self.format_convert_view is None:
            from views.dev_tools.format_convert_view import FormatConvertView
            self.format_convert_view = FormatConvertView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.format_convert_view
            self.current_sub_view_type = "format_convert"
            self.parent_container.content = self.format_convert_view
        self._safe_page_update()

    def _open_text_diff(self, e: ft.ControlEvent) -> None:
        """打开文本对比工具。"""
        self._hide_search_button()

        if self.text_diff_view is None:
            from views.dev_tools.text_diff_view import TextDiffView
            self.text_diff_view = TextDiffView(
                self._saved_page,
                on_back=self._back_to_main
            )

        if self.parent_container:
            self.current_sub_view = self.text_diff_view
            self.current_sub_view_type = "text_diff"
            self.parent_container.content = self.text_diff_view
        self._safe_page_update()

    def _open_crypto_tool(self, e: ft.ControlEvent) -> None:
        """打开加解密工具。"""
        self._hide_search_button()
        
        if self.crypto_tool_view is None:
            from views.dev_tools.crypto_tool_view import CryptoToolView
            self.crypto_tool_view = CryptoToolView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.crypto_tool_view
            self.current_sub_view_type = "crypto_tool"
            self.parent_container.content = self.crypto_tool_view
        self._safe_page_update()
    
    def _open_sql_formatter(self, e: ft.ControlEvent) -> None:
        """打开SQL格式化工具。"""
        self._hide_search_button()
        
        if self.sql_formatter_view is None:
            from views.dev_tools.sql_formatter_view import SqlFormatterView
            self.sql_formatter_view = SqlFormatterView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.sql_formatter_view
            self.current_sub_view_type = "sql_formatter"
            self.parent_container.content = self.sql_formatter_view
        self._safe_page_update()
    
    def _open_cron_tool(self, e: ft.ControlEvent) -> None:
        """打开Cron表达式工具。"""
        self._hide_search_button()
        
        if self.cron_tool_view is None:
            from views.dev_tools.cron_tool_view import CronToolView
            self.cron_tool_view = CronToolView(
                self._saved_page,
                on_back=self._back_to_main
            )
        
        if self.parent_container:
            self.current_sub_view = self.cron_tool_view
            self.current_sub_view_type = "cron_tool"
            self.parent_container.content = self.cron_tool_view
        self._safe_page_update()

    def _open_ssl_cert(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.ssl_cert_view is None:
            from views.dev_tools.ssl_cert_view import SslCertView
            self.ssl_cert_view = SslCertView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.ssl_cert_view
            self.current_sub_view_type = "ssl_cert"
            self.parent_container.content = self.ssl_cert_view
        self._safe_page_update()

    def _open_subnet_calc(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.subnet_calc_view is None:
            from views.dev_tools.subnet_calc_view import SubnetCalcView
            self.subnet_calc_view = SubnetCalcView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.subnet_calc_view
            self.current_sub_view_type = "subnet_calc"
            self.parent_container.content = self.subnet_calc_view
        self._safe_page_update()

    def _open_json_to_code(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.json_to_code_view is None:
            from views.dev_tools.json_to_code_view import JsonToCodeView
            self.json_to_code_view = JsonToCodeView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.json_to_code_view
            self.current_sub_view_type = "json_to_code"
            self.parent_container.content = self.json_to_code_view
        self._safe_page_update()

    def _open_curl_convert(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.curl_convert_view is None:
            from views.dev_tools.curl_convert_view import CurlConvertView
            self.curl_convert_view = CurlConvertView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.curl_convert_view
            self.current_sub_view_type = "curl_convert"
            self.parent_container.content = self.curl_convert_view
        self._safe_page_update()

    def _open_json_query_diff(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.json_query_diff_view is None:
            from views.dev_tools.json_query_diff_view import JsonQueryDiffView
            self.json_query_diff_view = JsonQueryDiffView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.json_query_diff_view
            self.current_sub_view_type = "json_query_diff"
            self.parent_container.content = self.json_query_diff_view
        self._safe_page_update()

    def _open_csv_tool(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.csv_tool_view is None:
            from views.dev_tools.csv_tool_view import CsvToolView
            self.csv_tool_view = CsvToolView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.csv_tool_view
            self.current_sub_view_type = "csv_tool"
            self.parent_container.content = self.csv_tool_view
        self._safe_page_update()

    def _open_url_parser(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.url_parser_view is None:
            from views.dev_tools.url_parser_view import UrlParserView
            self.url_parser_view = UrlParserView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.url_parser_view
            self.current_sub_view_type = "url_parser"
            self.parent_container.content = self.url_parser_view
        self._safe_page_update()

    def _open_radix_calc(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.radix_calc_view is None:
            from views.dev_tools.radix_calc_view import RadixCalcView
            self.radix_calc_view = RadixCalcView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.radix_calc_view
            self.current_sub_view_type = "radix_calc"
            self.parent_container.content = self.radix_calc_view
        self._safe_page_update()

    def _open_keygen(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.keygen_view is None:
            from views.dev_tools.keygen_view import KeygenView
            self.keygen_view = KeygenView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.keygen_view
            self.current_sub_view_type = "keygen"
            self.parent_container.content = self.keygen_view
        self._safe_page_update()

    def _open_text_process(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.text_process_view is None:
            from views.dev_tools.text_process_view import TextProcessView
            self.text_process_view = TextProcessView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.text_process_view
            self.current_sub_view_type = "text_process"
            self.parent_container.content = self.text_process_view
        self._safe_page_update()

    def _open_env_tool(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.env_tool_view is None:
            from views.dev_tools.env_tool_view import EnvToolView
            self.env_tool_view = EnvToolView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.env_tool_view
            self.current_sub_view_type = "env_tool"
            self.parent_container.content = self.env_tool_view
        self._safe_page_update()

    def _open_mock_data(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.mock_data_view is None:
            from views.dev_tools.mock_data_view import MockDataView
            self.mock_data_view = MockDataView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.mock_data_view
            self.current_sub_view_type = "mock_data"
            self.parent_container.content = self.mock_data_view
        self._safe_page_update()

    def _open_chmod_cheatsheet(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.chmod_cheatsheet_view is None:
            from views.dev_tools.chmod_cheatsheet_view import ChmodCheatsheetView
            self.chmod_cheatsheet_view = ChmodCheatsheetView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.chmod_cheatsheet_view
            self.current_sub_view_type = "chmod_cheatsheet"
            self.parent_container.content = self.chmod_cheatsheet_view
        self._safe_page_update()

    def _open_port_process(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.port_process_view is None:
            from views.dev_tools.port_process_view import PortProcessView
            self.port_process_view = PortProcessView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.port_process_view
            self.current_sub_view_type = "port_process"
            self.parent_container.content = self.port_process_view
        self._safe_page_update()

    def _open_sqlite_viewer(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.sqlite_viewer_view is None:
            from views.dev_tools.sqlite_viewer_view import SqliteViewerView
            self.sqlite_viewer_view = SqliteViewerView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.sqlite_viewer_view
            self.current_sub_view_type = "sqlite_viewer"
            self.parent_container.content = self.sqlite_viewer_view
        self._safe_page_update()

    def _open_local_server(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.local_server_view is None:
            from views.dev_tools.local_server_view import LocalServerView
            self.local_server_view = LocalServerView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.local_server_view
            self.current_sub_view_type = "local_server"
            self.parent_container.content = self.local_server_view
        self._safe_page_update()

    def _open_webhook_inspector(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.webhook_inspector_view is None:
            from views.dev_tools.webhook_inspector_view import WebhookInspectorView
            self.webhook_inspector_view = WebhookInspectorView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.webhook_inspector_view
            self.current_sub_view_type = "webhook_inspector"
            self.parent_container.content = self.webhook_inspector_view
        self._safe_page_update()

    def _open_http_bench(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.http_bench_view is None:
            from views.dev_tools.http_bench_view import HttpBenchView
            self.http_bench_view = HttpBenchView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.http_bench_view
            self.current_sub_view_type = "http_bench"
            self.parent_container.content = self.http_bench_view
        self._safe_page_update()

    def _open_totp_tool(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.totp_tool_view is None:
            from views.dev_tools.totp_tool_view import TotpToolView
            self.totp_tool_view = TotpToolView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.totp_tool_view
            self.current_sub_view_type = "totp_tool"
            self.parent_container.content = self.totp_tool_view
        self._safe_page_update()

    def _open_docker_convert(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.docker_convert_view is None:
            from views.dev_tools.docker_convert_view import DockerConvertView
            self.docker_convert_view = DockerConvertView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.docker_convert_view
            self.current_sub_view_type = "docker_convert"
            self.parent_container.content = self.docker_convert_view
        self._safe_page_update()

    def _open_config_gen(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.config_gen_view is None:
            from views.dev_tools.config_gen_view import ConfigGenView
            self.config_gen_view = ConfigGenView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.config_gen_view
            self.current_sub_view_type = "config_gen"
            self.parent_container.content = self.config_gen_view
        self._safe_page_update()

    def _open_id_inspector(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.id_inspector_view is None:
            from views.dev_tools.id_inspector_view import IdInspectorView
            self.id_inspector_view = IdInspectorView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.id_inspector_view
            self.current_sub_view_type = "id_inspector"
            self.parent_container.content = self.id_inspector_view
        self._safe_page_update()

    def _open_unicode_inspector(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.unicode_inspector_view is None:
            from views.dev_tools.unicode_inspector_view import UnicodeInspectorView
            self.unicode_inspector_view = UnicodeInspectorView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.unicode_inspector_view
            self.current_sub_view_type = "unicode_inspector"
            self.parent_container.content = self.unicode_inspector_view
        self._safe_page_update()

    def _open_log_analyzer(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.log_analyzer_view is None:
            from views.dev_tools.log_analyzer_view import LogAnalyzerView
            self.log_analyzer_view = LogAnalyzerView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.log_analyzer_view
            self.current_sub_view_type = "log_analyzer"
            self.parent_container.content = self.log_analyzer_view
        self._safe_page_update()

    def _open_web_css_tool(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.web_css_tool_view is None:
            from views.dev_tools.web_css_tool_view import WebCssToolView
            self.web_css_tool_view = WebCssToolView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.web_css_tool_view
            self.current_sub_view_type = "web_css_tool"
            self.parent_container.content = self.web_css_tool_view
        self._safe_page_update()

    def _open_llm_token(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.llm_token_view is None:
            from views.dev_tools.llm_token_view import LlmTokenView
            self.llm_token_view = LlmTokenView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.llm_token_view
            self.current_sub_view_type = "llm_token"
            self.parent_container.content = self.llm_token_view
        self._safe_page_update()

    def _open_reverse_proxy(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.reverse_proxy_view is None:
            from views.dev_tools.reverse_proxy_view import ReverseProxyView
            self.reverse_proxy_view = ReverseProxyView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.reverse_proxy_view
            self.current_sub_view_type = "reverse_proxy"
            self.parent_container.content = self.reverse_proxy_view
        self._safe_page_update()

    def _open_openapi_mock(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.openapi_mock_view is None:
            from views.dev_tools.openapi_mock_view import OpenApiMockView
            self.openapi_mock_view = OpenApiMockView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.openapi_mock_view
            self.current_sub_view_type = "openapi_mock"
            self.parent_container.content = self.openapi_mock_view
        self._safe_page_update()

    def _open_http_probe(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.http_probe_view is None:
            from views.dev_tools.http_probe_view import HttpProbeView
            self.http_probe_view = HttpProbeView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.http_probe_view
            self.current_sub_view_type = "http_probe"
            self.parent_container.content = self.http_probe_view
        self._safe_page_update()

    def _open_hex_inspector(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.hex_inspector_view is None:
            from views.dev_tools.hex_inspector_view import HexInspectorView
            self.hex_inspector_view = HexInspectorView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.hex_inspector_view
            self.current_sub_view_type = "hex_inspector"
            self.parent_container.content = self.hex_inspector_view
        self._safe_page_update()

    def _open_git_changelog(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.git_changelog_view is None:
            from views.dev_tools.git_changelog_view import GitChangelogView
            self.git_changelog_view = GitChangelogView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.git_changelog_view
            self.current_sub_view_type = "git_changelog"
            self.parent_container.content = self.git_changelog_view
        self._safe_page_update()

    def _open_mermaid_table(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.mermaid_table_view is None:
            from views.dev_tools.mermaid_table_view import MermaidTableView
            self.mermaid_table_view = MermaidTableView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.mermaid_table_view
            self.current_sub_view_type = "mermaid_table"
            self.parent_container.content = self.mermaid_table_view
        self._safe_page_update()

    def _open_remote_manager(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.remote_manager_view is None:
            from views.dev_tools.remote_manager_view import RemoteManagerView
            self.remote_manager_view = RemoteManagerView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.remote_manager_view
            self.current_sub_view_type = "remote_manager"
            self.parent_container.content = self.remote_manager_view
        self._safe_page_update()

    def _open_cloud_dns(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.cloud_dns_view is None:
            from views.dev_tools.cloud_dns_view import CloudDnsView
            self.cloud_dns_view = CloudDnsView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.cloud_dns_view
            self.current_sub_view_type = "cloud_dns"
            self.parent_container.content = self.cloud_dns_view
        self._safe_page_update()

    def _open_redis_manager(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.redis_manager_view is None:
            from views.dev_tools.redis_manager_view import RedisManagerView
            self.redis_manager_view = RedisManagerView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.redis_manager_view
            self.current_sub_view_type = "redis_manager"
            self.parent_container.content = self.redis_manager_view
        self._safe_page_update()

    def _open_mcp_inspector(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.mcp_inspector_view is None:
            from views.dev_tools.mcp_inspector_view import McpInspectorView
            self.mcp_inspector_view = McpInspectorView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.mcp_inspector_view
            self.current_sub_view_type = "mcp_inspector"
            self.parent_container.content = self.mcp_inspector_view
        self._safe_page_update()

    def _open_docker_panel(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.docker_panel_view is None:
            from views.dev_tools.docker_panel_view import DockerPanelView
            self.docker_panel_view = DockerPanelView(self._saved_page, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.docker_panel_view
            self.current_sub_view_type = "docker_panel"
            self.parent_container.content = self.docker_panel_view
        self._safe_page_update()

    def _open_har_analyzer(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.har_analyzer_view is None:
            from views.dev_tools.har_analyzer_view import HarAnalyzerView
            self.har_analyzer_view = HarAnalyzerView(self._saved_page, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.har_analyzer_view
            self.current_sub_view_type = "har_analyzer"
            self.parent_container.content = self.har_analyzer_view
        self._safe_page_update()

    def _open_mqtt_client(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.mqtt_client_view is None:
            from views.dev_tools.mqtt_client_view import MqttClientView
            self.mqtt_client_view = MqttClientView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.mqtt_client_view
            self.current_sub_view_type = "mqtt_client"
            self.parent_container.content = self.mqtt_client_view
        self._safe_page_update()

    def _open_mtr_tool(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.mtr_tool_view is None:
            from views.dev_tools.mtr_tool_view import MtrToolView
            self.mtr_tool_view = MtrToolView(self._saved_page, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.mtr_tool_view
            self.current_sub_view_type = "mtr_tool"
            self.parent_container.content = self.mtr_tool_view
        self._safe_page_update()

    def _open_github_accel(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.github_accel_view is None:
            from views.dev_tools.github_accel_view import GithubAccelView
            self.github_accel_view = GithubAccelView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.github_accel_view
            self.current_sub_view_type = "github_accel"
            self.parent_container.content = self.github_accel_view
        self._safe_page_update()

    def _open_ftp_server(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.ftp_server_view is None:
            from views.dev_tools.ftp_server_view import FtpServerView
            self.ftp_server_view = FtpServerView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.ftp_server_view
            self.current_sub_view_type = "ftp_server"
            self.parent_container.content = self.ftp_server_view
        self._safe_page_update()

    def _open_git_workbench(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.git_workbench_view is None:
            from views.dev_tools.git_workbench_view import GitWorkbenchView
            self.git_workbench_view = GitWorkbenchView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.git_workbench_view
            self.current_sub_view_type = "git_workbench"
            self.parent_container.content = self.git_workbench_view
        self._safe_page_update()

    def _open_infra_config_tool(self, e: ft.ControlEvent = None) -> None:
        self._hide_search_button()
        if self.infra_config_tool_view is None:
            from views.dev_tools.infra_config_view import InfraConfigView
            self.infra_config_tool_view = InfraConfigView(self._saved_page, self.config_service, on_back=self._back_to_main)
        if self.parent_container:
            self.current_sub_view = self.infra_config_tool_view
            self.current_sub_view_type = "infra_config_tool"
            self.parent_container.content = self.infra_config_tool_view
        self._safe_page_update()
    
    def _dispose_current_sub_view(self) -> None:
        """销毁当前活跃子视图并释放其内存与后台协程/监听句柄。"""
        if self.current_sub_view_type:
            view_map = {
                "encoding_convert": "encoding_convert_view",
                "base64_to_image": "base64_to_image_view",
                "http_client": "http_client_view",
                "websocket_client": "websocket_client_view",
                "encoder_decoder": "encoder_decoder_view",
                "regex_tester": "regex_tester_view",
                "timestamp_tool": "timestamp_tool_view",
                "jwt_tool": "jwt_tool_view",
                "uuid_generator": "uuid_generator_view",
                "color_tool": "color_tool_view",
                "markdown_viewer": "markdown_viewer_view",
                "dns_lookup": "dns_lookup_view",
                "port_scanner": "port_scanner_view",
                "format_convert": "format_convert_view",
                "text_diff": "text_diff_view",
                "crypto_tool": "crypto_tool_view",
                "sql_formatter": "sql_formatter_view",
                "cron_tool": "cron_tool_view",
                "ssl_cert": "ssl_cert_view",
                "subnet_calc": "subnet_calc_view",
                "json_to_code": "json_to_code_view",
                "curl_convert": "curl_convert_view",
                "json_query_diff": "json_query_diff_view",
                "csv_tool": "csv_tool_view",
                "url_parser": "url_parser_view",
                "radix_calc": "radix_calc_view",
                "keygen": "keygen_view",
                "text_process": "text_process_view",
                "env_tool": "env_tool_view",
                "mock_data": "mock_data_view",
                "chmod_cheatsheet": "chmod_cheatsheet_view",
                "port_process": "port_process_view",
                "sqlite_viewer": "sqlite_viewer_view",
                "local_server": "local_server_view",
                "webhook_inspector": "webhook_inspector_view",
                "http_bench": "http_bench_view",
                "totp_tool": "totp_tool_view",
                "docker_convert": "docker_convert_view",
                "config_gen": "config_gen_view",
                "id_inspector": "id_inspector_view",
                "unicode_inspector": "unicode_inspector_view",
                "log_analyzer": "log_analyzer_view",
                "web_css_tool": "web_css_tool_view",
                "llm_token": "llm_token_view",
                "reverse_proxy": "reverse_proxy_view",
                "openapi_mock": "openapi_mock_view",
                "http_probe": "http_probe_view",
                "hex_inspector": "hex_inspector_view",
                "git_changelog": "git_changelog_view",
                "mermaid_table": "mermaid_table_view",
                "remote_manager": "remote_manager_view",
                "cloud_dns": "cloud_dns_view",
                "redis_manager": "redis_manager_view",
                "mcp_inspector": "mcp_inspector_view",
                "docker_panel": "docker_panel_view",
                "har_analyzer": "har_analyzer_view",
                "mqtt_client": "mqtt_client_view",
                "mtr_tool": "mtr_tool_view",
                "github_accel": "github_accel_view",
                "ftp_server": "ftp_server_view",
                "git_workbench": "git_workbench_view",
                "infra_config_tool": "infra_config_tool_view",
            }
            view_attr = view_map.get(self.current_sub_view_type)
            if view_attr:
                view_instance = getattr(self, view_attr, None)
                if view_instance is not None:
                    from services.active_tools_service import ActiveToolsManager
                    if ActiveToolsManager.instance().try_retain(
                        self, "dev", self.current_sub_view_type, view_instance, view_attr
                    ):
                        self.current_sub_view = None
                        self.current_sub_view_type = None
                        return
                    if hasattr(view_instance, "cleanup"):
                        try:
                            view_instance.cleanup()
                        except Exception:
                            pass
                setattr(self, view_attr, None)
        elif self.current_sub_view is not None and hasattr(self.current_sub_view, "cleanup"):
            try:
                self.current_sub_view.cleanup()
            except Exception:
                pass
        self.current_sub_view = None
        self.current_sub_view_type = None

    def _back_to_main(self) -> None:
        """返回主界面（使用路由导航）。"""
        self._dispose_current_sub_view()

        # 先立即恢复主界面（配合常驻隔离槽位可在几毫秒内完成切换），再延迟释放内存
        if self.parent_container:
            self.parent_container.content = self
            self._show_search_button()
            self._safe_page_update()
    
    def restore_state(self) -> bool:
        """恢复之前的视图状态。
        
        Returns:
            是否成功恢复到子视图
        """
        if self.current_sub_view and self.parent_container:
            self.parent_container.content = self.current_sub_view
            self._safe_page_update()
            return True
        return False
    
    def open_tool(self, tool_name: str) -> None:
        """根据工具名称打开对应的工具。
        
        Args:
            tool_name: 工具名称，如 "encoding", "json_viewer", "base64_to_image", "http_client", "websocket_client" 等
        """
        # tool_name 到 current_sub_view_type 的映射（处理不一致的命名）
        tool_to_view_type = {
            "encoding": "encoding_convert",
        }
        expected_view_type = tool_to_view_type.get(tool_name, tool_name)
        
        # 如果当前已经打开了该工具，直接返回现有视图，不创建新实例
        if self.current_sub_view_type == expected_view_type and self.current_sub_view is not None:
            # 确保当前视图显示在容器中
            if self.parent_container and self.parent_container.content != self.current_sub_view:
                self.parent_container.content = self.current_sub_view
                self._safe_page_update()
            return

        # 跨子工具直跳（如 ⌘K / 智能路由）时，先清理上一个子视图防止内存与协程泄漏
        if self.current_sub_view is not None:
            self._dispose_current_sub_view()
        
        # 记录工具使用次数
        from utils import get_tool
        tool_id = f"dev.{tool_name}"
        tool_meta = get_tool(tool_id)
        if tool_meta:
            self.config_service.record_tool_usage(tool_meta.name)
        
        # 工具名称到方法的映射
        tool_map = {
            "encoding": self._open_encoding_convert,
            "json_viewer": self._open_json_viewer,
            "base64_to_image": self._open_base64_to_image,
            "http_client": self._open_http_client,
            "websocket_client": self._open_websocket_client,
            "encoder_decoder": self._open_encoder_decoder,
            "regex_tester": self._open_regex_tester,
            "timestamp_tool": self._open_timestamp_tool,
            "jwt_tool": self._open_jwt_tool,
            "uuid_generator": self._open_uuid_generator,
            "color_tool": self._open_color_tool,
            "markdown_viewer": self._open_markdown_viewer,
            "dns_lookup": self._open_dns_lookup,
            "port_scanner": self._open_port_scanner,
            "format_convert": self._open_format_convert,
            "text_diff": self._open_text_diff,
            "crypto_tool": self._open_crypto_tool,
            "sql_formatter": self._open_sql_formatter,
            "cron_tool": self._open_cron_tool,
            "ssl_cert": self._open_ssl_cert,
            "subnet_calc": self._open_subnet_calc,
            "json_to_code": self._open_json_to_code,
            "curl_convert": self._open_curl_convert,
            "json_query_diff": self._open_json_query_diff,
            "csv_tool": self._open_csv_tool,
            "url_parser": self._open_url_parser,
            "radix_calc": self._open_radix_calc,
            "keygen": self._open_keygen,
            "text_process": self._open_text_process,
            "env_tool": self._open_env_tool,
            "mock_data": self._open_mock_data,
            "chmod_cheatsheet": self._open_chmod_cheatsheet,
            "port_process": self._open_port_process,
            "sqlite_viewer": self._open_sqlite_viewer,
            "local_server": self._open_local_server,
            "webhook_inspector": self._open_webhook_inspector,
            "http_bench": self._open_http_bench,
            "totp_tool": self._open_totp_tool,
            "docker_convert": self._open_docker_convert,
            "config_gen": self._open_config_gen,
            "id_inspector": self._open_id_inspector,
            "unicode_inspector": self._open_unicode_inspector,
            "log_analyzer": self._open_log_analyzer,
            "web_css_tool": self._open_web_css_tool,
            "llm_token": self._open_llm_token,
            "reverse_proxy": self._open_reverse_proxy,
            "openapi_mock": self._open_openapi_mock,
            "http_probe": self._open_http_probe,
            "hex_inspector": self._open_hex_inspector,
            "git_changelog": self._open_git_changelog,
            "mermaid_table": self._open_mermaid_table,
            "remote_manager": self._open_remote_manager,
            "cloud_dns": self._open_cloud_dns,
            "redis_manager": self._open_redis_manager,
            "mcp_inspector": self._open_mcp_inspector,
            "docker_panel": self._open_docker_panel,
            "har_analyzer": self._open_har_analyzer,
            "mqtt_client": self._open_mqtt_client,
            "mtr_tool": self._open_mtr_tool,
            "github_accel": self._open_github_accel,
            "ftp_server": self._open_ftp_server,
            "git_workbench": self._open_git_workbench,
            "infra_config_tool": self._open_infra_config_tool,
        }
        
        # 查找并调用对应的方法
        if tool_name in tool_map:
            tool_map[tool_name](None)  # 传递 None 作为事件参数
            
            # 处理从推荐视图传递的待处理文件
            if hasattr(self._saved_page, '_pending_drop_files') and self._saved_page._pending_drop_files:
                pending_files = self._saved_page._pending_drop_files
                self._saved_page._pending_drop_files = None
                self._saved_page._pending_tool_id = None
                
                # 让当前子视图处理文件
                if self.current_sub_view and hasattr(self.current_sub_view, 'add_files'):
                    self.current_sub_view.add_files(pending_files)
    
    def _on_scroll(self, e: ft.OnScrollEvent) -> None:
        """跟踪滚动位置。"""
        self._scroll_offset_y = e.pixels
    
    def _show_snackbar(self, message: str) -> None:
        """显示提示消息。"""
        snackbar = ft.SnackBar(
            content=ft.Text(message),
            duration=3000,
        )
        self._saved_page.show_dialog(snackbar)
    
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
        category_header_height = 0  # 分类标题区域高度
        
        # 调整坐标
        local_x = x - nav_width - self._content_padding
        local_y = y - title_height - category_header_height - self._content_padding + self._scroll_offset_y
        
        if local_x < 0 or local_y < 0:
            self._show_snackbar("请将文件拖放到工具卡片上")
            return
        
        # 计算行列
        window_width = self._saved_page.window.width or 1000
        content_width = window_width - nav_width - self._content_padding * 2
        index = tool_grid_index(window_width, content_width, local_x, local_y)
        
        if index < 0 or index >= len(self._drop_tool_map):
            self._show_snackbar("请将文件拖放到工具卡片上")
            return
        
        tool_name, supported_exts, open_func, view_attr, accept_any = self._drop_tool_map[index]
        
        if not open_func:
            self._show_snackbar(f"「{tool_name}」不支持文件拖放")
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
        
        # 过滤文件（如果 accept_any 为 True，则接受所有文件）
        if accept_any:
            supported_files = all_files
        else:
            supported_files = [f for f in all_files if f.suffix.lower() in supported_exts]
        
        if not supported_files:
            self._show_snackbar(f"「{tool_name}」不支持该格式")
            return
        
        # 保存待处理的文件
        self._pending_drop_files = supported_files
        self._pending_view_attr = view_attr
        
        # 打开工具
        open_func(None)
        
        # 导入文件到工具
        self._import_pending_files()
    
    def _import_pending_files(self) -> None:
        """将待处理文件导入到当前工具视图。"""
        if not hasattr(self, '_pending_drop_files') or not self._pending_drop_files:
            return
        
        # 直接使用 current_sub_view，因为有些视图（如 JSON 查看器）没有保存到类属性
        if self.current_sub_view and hasattr(self.current_sub_view, 'add_files'):
            self.current_sub_view.add_files(self._pending_drop_files)
        
        self._pending_drop_files = []
        self._pending_view_attr = None
