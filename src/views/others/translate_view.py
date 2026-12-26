# -*- coding: utf-8 -*-
"""翻译工具视图模块。

提供文本翻译功能的用户界面，支持 AI 翻译和 Bing 翻译。
"""

import asyncio
import threading
from typing import Optional, TYPE_CHECKING

import flet as ft
from components.workspace_ui import (
    workspace_switch,
    ResizableSplitRow,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)

from constants import (
    BORDER_RADIUS_MEDIUM,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
)
from services.translate_service import TranslateService, SUPPORTED_LANGUAGES
from services.ai_subtitle_fix_service import (
    AISubtitleFixService,
    apply_glossary_placeholder_post,
    apply_glossary_placeholder_pre,
    parse_glossary_text,
)
from utils import logger

if TYPE_CHECKING:
    from services.config_service import ConfigService


class TranslateView(ft.Container):
    """翻译工具视图类。
    
    提供文本翻译功能，支持：
    - Bing 翻译（免费，无需配置）
    - AI 翻译（需要配置 API Key，翻译质量更高）
    """

    def __init__(
        self,
        page: ft.Page,
        config_service: 'ConfigService',
        on_back: Optional[callable] = None
    ) -> None:
        """初始化翻译工具视图。
        
        Args:
            page: Flet页面对象
            config_service: 配置服务实例
            on_back: 返回按钮回调函数
        """
        super().__init__()
        self._page: ft.Page = page
        self.config_service: 'ConfigService' = config_service
        self.on_back: Optional[callable] = on_back
        
        # 翻译服务
        self.bing_service: TranslateService = TranslateService()
        self.ai_service: AISubtitleFixService = AISubtitleFixService()

        # 加载 AI 配置（OpenAI 兼容）
        self.ai_service.set_config(
            base_url=self.config_service.get_config_value("ai_translate_base_url", ""),
            api_key=self.config_service.get_config_value("ai_translate_api_key", ""),
            model=self.config_service.get_config_value("ai_translate_model", ""),
        )
        self._sync_glossary_to_service()
        
        self.is_translating: bool = False
        
        self.expand: bool = True
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 构建界面
        self._build_ui()
    
    def _build_ui(self) -> None:
        """构建用户界面。"""
        # 返回按钮和标题
        header: ft.Row = tool_header('文本翻译', "", lambda _: self.on_back() if self.on_back else None)
        
        # 翻译引擎选择
        self.engine_selector: ft.RadioGroup = ft.RadioGroup(
            value="bing",
            content=ft.Row(
                controls=[
                    ft.Radio(value="bing", label="Bing 翻译（免费）"),
                    ft.Radio(value="ai", label="AI 翻译（更精准）"),
                ],
                spacing=PADDING_LARGE,
            ),
            on_change=self._on_engine_change,
        )
        
        # AI 配置区域（OpenAI 兼容）
        self.ai_base_url_field: ft.TextField = workspace_text_field(
            label="Base URL",
            hint_text="https://api.openai.com/v1",
            value=self.config_service.get_config_value("ai_translate_base_url", ""),
            on_change=self._on_ai_config_change,
            expand=True,
        )
        self.ai_api_key_field: ft.TextField = workspace_text_field(
            label="API Key",
            hint_text="sk-...",
            password=True,
            can_reveal_password=True,
            value=self.config_service.get_config_value("ai_translate_api_key", ""),
            on_change=self._on_ai_config_change,
            expand=True,
        )
        self.ai_model_field: ft.TextField = workspace_text_field(
            label="模型名称",
            hint_text="gpt-4o-mini",
            value=self.config_service.get_config_value("ai_translate_model", ""),
            on_change=self._on_ai_config_change,
            expand=True,
        )

        ai_fields = [self.ai_base_url_field, self.ai_api_key_field, self.ai_model_field]
        for field in ai_fields:
            field.expand = None
        self.ai_config_container: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    ft.ResponsiveRow([ft.Container(field, col={"xs": 12, "md": 4}) for field in ai_fields]),
                    ft.Text(
                        "使用兼容 OpenAI 的 Chat Completions 接口（/v1/chat/completions）",
                        size=12,
                        color=ft.Colors.GREY_600,
                    ),
                ],
                spacing=PADDING_SMALL,
            ),
            visible=False,
            padding=ft.Padding.only(top=PADDING_SMALL),
        )
        
        # 语言选择
        # 源语言选项（包含自动检测）
        source_lang_options = [ft.dropdown.Option("", "自动检测")]
        for code, name in SUPPORTED_LANGUAGES.items():
            source_lang_options.append(ft.dropdown.Option(code, name))
        
        self.source_lang_dropdown: ft.Dropdown = workspace_dropdown(
            label="源语言",
            options=source_lang_options,
            value="",
            width=180,
        )
        
        # 目标语言选项
        target_lang_options = []
        for code, name in SUPPORTED_LANGUAGES.items():
            target_lang_options.append(ft.dropdown.Option(code, name))
        
        self.target_lang_dropdown: ft.Dropdown = workspace_dropdown(
            label="目标语言",
            options=target_lang_options,
            value="zh-Hans",
            width=180,
        )
        
        # 交换按钮
        swap_btn: ft.IconButton = ft.IconButton(
            icon=ft.Icons.SWAP_HORIZ,
            tooltip="交换语言",
            on_click=self._on_swap_lang,
        )
        
        self.auto_switch: ft.Switch = workspace_switch(
            value=True,
            scale=0.82,
        )
        self.glossary_btn: ft.OutlinedButton = ft.OutlinedButton(
            content=self._get_glossary_btn_label(),
            icon=ft.Icons.MENU_BOOK_OUTLINED,
            tooltip="配置自定义术语词典（如 Alice = 艾丽丝），在 Bing 与 AI 翻译中均生效",
            on_click=self._open_glossary_dialog,
        )
        lang_row: ft.Row = ft.Row(
            controls=[
                self.source_lang_dropdown,
                swap_btn,
                self.target_lang_dropdown,
                self.glossary_btn,
                ft.Row([self.auto_switch, ft.Text("智能互译 & 自动翻译", size=12)], spacing=4, tight=True),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            alignment=ft.MainAxisAlignment.START,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        
        # 输入文本框
        self.input_text: ft.TextField = workspace_text_field(
            label="输入文本",
            hint_text="在此输入或粘贴要翻译的文本...",
            multiline=True,
            expand=True,
            on_change=self._on_input_change,
        )
        
        # 字数统计
        self.char_count_text: ft.Text = ft.Text(
            "0 字符",
            size=12,
            color=ft.Colors.GREY_600,
        )
        
        # 翻译按钮
        self.translate_btn: ft.Button = ft.Button(
            content="翻译",
            icon=ft.Icons.TRANSLATE,
            on_click=self._on_translate,
            disabled=True,
        )
        
        # 清空按钮
        clear_btn: ft.TextButton = ft.TextButton(
            content="清空",
            icon=ft.Icons.CLEAR_ALL,
            on_click=self._on_clear,
        )
        
        # 进度指示器
        self.progress_ring: ft.ProgressRing = ft.ProgressRing(
            width=20,
            height=20,
            stroke_width=2,
            visible=False,
        )
        
        input_area: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    self.input_text,
                    ft.Row(
                        controls=[
                            self.char_count_text,
                            ft.Container(expand=True),
                            clear_btn,
                            self.progress_ring,
                            self.translate_btn,
                        ],
                        alignment=ft.MainAxisAlignment.END,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=PADDING_SMALL,
                expand=True,
            ),
            padding=PADDING_MEDIUM,
            border_radius=BORDER_RADIUS_MEDIUM,
            bgcolor=ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE),
            expand=True,
        )
        
        # 输出文本框
        self.output_text: ft.TextField = workspace_text_field(
            label="翻译结果",
            hint_text="翻译结果将显示在这里...",
            multiline=True,
            read_only=True,
            expand=True,
        )
        
        # 复制按钮
        self.copy_btn: ft.IconButton = ft.IconButton(
            icon=ft.Icons.COPY,
            tooltip="复制结果",
            on_click=self._on_copy,
            disabled=True,
        )
        
        output_area: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    self.output_text,
                    ft.Row(
                        controls=[
                            ft.Container(expand=True),
                            self.copy_btn,
                        ],
                        alignment=ft.MainAxisAlignment.END,
                    ),
                ],
                spacing=PADDING_SMALL,
                expand=True,
            ),
            padding=PADDING_MEDIUM,
            border_radius=BORDER_RADIUS_MEDIUM,
            bgcolor=ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE),
            expand=True,
        )
        
        for panel in (input_area, output_area):
            panel.padding = 0
            panel.bgcolor = None
        self.engine_selector.content.wrap = False
        self.input_text.label = None
        self.output_text.label = None
        input_area.content.controls.insert(0, ft.Text("原文", size=14, weight=ft.FontWeight.W_500))
        output_area.content.controls.insert(0, ft.Text("译文", size=14, weight=ft.FontWeight.W_500))

        # 翻译区域（左右可拖拽分栏）
        translate_area = ResizableSplitRow(
            workspace_panel(input_area.content, expand=True),
            workspace_panel(output_area.content, expand=True),
            page=self._page,
            initial_ratio=0.5,
        )

        # 主内容
        self.content = ft.Column(
            controls=[
                header,
                ft.Container(
                    content=ft.Column(
                        controls=[
                            self.engine_selector,
                            self.ai_config_container,
                        ],
                        spacing=PADDING_SMALL,
                    ),
                    padding=ft.Padding.only(bottom=PADDING_SMALL),
                ),
                lang_row,
                translate_area,
            ],
            spacing=PADDING_MEDIUM,
            expand=True,
        )
    
    def _on_engine_change(self, e) -> None:
        """翻译引擎切换事件。"""
        is_ai = self.engine_selector.value == "ai"
        self.ai_config_container.visible = is_ai
        self._safe_update()
    
    def _on_ai_config_change(self, e) -> None:
        """AI 配置变更事件（Base URL / API Key / 模型任一变更都会触发）。"""
        base_url = (self.ai_base_url_field.value or "").strip()
        api_key = (self.ai_api_key_field.value or "").strip()
        model = (self.ai_model_field.value or "").strip()
        self.ai_service.set_config(base_url=base_url, api_key=api_key, model=model)
        self.config_service.set_config_value("ai_translate_base_url", base_url)
        self.config_service.set_config_value("ai_translate_api_key", api_key)
        self.config_service.set_config_value("ai_translate_model", model)
    
    def _on_swap_lang(self, e) -> None:
        """交换源语言和目标语言（即使源语言为自动检测也支持中英快速对调）。"""
        source = self.source_lang_dropdown.value
        target = self.target_lang_dropdown.value or "zh-Hans"

        if not source:
            self.target_lang_dropdown.value = "en" if target.startswith("zh") else "zh-Hans"
        else:
            self.source_lang_dropdown.value = target
            self.target_lang_dropdown.value = source

        input_val = self.input_text.value
        output_val = self.output_text.value

        if output_val:
            self.input_text.value = output_val
            self.output_text.value = input_val
            self._update_char_count()

        self._safe_update()

    def _on_input_change(self, e) -> None:
        """输入文本变更事件（支持中英方向自动识别与 Bing 停顿自动翻译）。"""
        self._update_char_count()
        txt = (self.input_text.value or "").strip()
        has_text = bool(txt)
        self.translate_btn.disabled = not has_text or self.is_translating

        if has_text and getattr(self, "auto_switch", None) and self.auto_switch.value:
            # 当源语言处于“自动检测”时，结合平假名/片假名/谚文判断，避免将日韩文误判为中文
            if not self.source_lang_dropdown.value:
                kana_hangul_cnt = sum(
                    1 for ch in txt
                    if ("\u3040" <= ch <= "\u30ff") or ("\u31f0" <= ch <= "\u31ff") or ("\uac00" <= ch <= "\ud7af")
                )
                cjk_cnt = sum(1 for ch in txt if "\u4e00" <= ch <= "\u9fff")
                alpha_cnt = sum(1 for ch in txt if ch.isascii() and ch.isalpha())
                if kana_hangul_cnt > 0:
                    if self.target_lang_dropdown.value == "en":
                        self.target_lang_dropdown.value = "zh-Hans"
                elif cjk_cnt >= 2 and cjk_cnt * 2 >= alpha_cnt and self.target_lang_dropdown.value == "zh-Hans":
                    self.target_lang_dropdown.value = "en"
                elif cjk_cnt == 0 and alpha_cnt >= 3 and self.target_lang_dropdown.value == "en":
                    self.target_lang_dropdown.value = "zh-Hans"

            # Bing 免费模式下支持 650ms 停顿防抖自动翻译
            if self.engine_selector.value == "bing" and len(txt) <= 1500 and type(self._page).__name__ != "MagicMock":
                seq = getattr(self, "_debounce_seq", 0) + 1
                self._debounce_seq = seq

                async def _debounced(my_seq: int = seq) -> None:
                    await asyncio.sleep(0.65)
                    if getattr(self, "_debounce_seq", 0) == my_seq and not self.is_translating:
                        await self._on_translate(None)

                self._page.run_task(_debounced)

        self._safe_update()
    
    def _update_char_count(self) -> None:
        """更新字数统计。"""
        text = self.input_text.value or ""
        self.char_count_text.value = f"{len(text)} 字符"
    
    def _on_clear(self, e) -> None:
        """清空输入和输出。"""
        self._debounce_seq = getattr(self, "_debounce_seq", 0) + 1
        self.input_text.value = ""
        self.output_text.value = ""
        self.copy_btn.disabled = True
        self.translate_btn.disabled = True
        self._update_char_count()
        self._safe_update()
    
    async def _on_translate(self, e) -> None:
        """执行翻译。"""
        self._debounce_seq = getattr(self, "_debounce_seq", 0) + 1
        text = self.input_text.value
        if not text or not text.strip():
            return
        
        engine = self.engine_selector.value
        
        # AI 翻译需要检查 Base URL / API Key / 模型是否都已配置
        if engine == "ai" and not self.ai_service.is_configured():
            self._show_message("请先配置 AI 的 Base URL、API Key 和模型", is_error=True)
            return
        
        self.is_translating = True
        self.translate_btn.disabled = True
        self.progress_ring.visible = True
        self._safe_update()
        
        try:
            source_lang = self.source_lang_dropdown.value
            target_lang = self.target_lang_dropdown.value
            
            if engine == "bing":
                # Bing 翻译（异步，支持自定义术语词典占位保护）
                active_glossary = self._get_active_glossary()
                pre_text, replacements = apply_glossary_placeholder_pre(text, active_glossary)
                result = await self.bing_service.translate(pre_text, target_lang, source_lang)
                
                if result["code"] == 200:
                    translated = apply_glossary_placeholder_post(result["data"]["text"], replacements)
                else:
                    raise ValueError(result["message"])
            else:
                # AI 翻译（同步方法，用 asyncio.to_thread 在线程池中执行）
                self._sync_glossary_to_service()
                ai_target = self._convert_lang_code(target_lang)
                ai_source = self._convert_lang_code(source_lang) if source_lang else "auto"
                translated = await asyncio.to_thread(
                    self.ai_service.translate_text, text, ai_target, ai_source
                )
            
            # 更新 UI（在主事件循环中，update 可以正常工作）
            self.output_text.value = translated
            self.copy_btn.disabled = False
            logger.info(f"翻译完成 ({engine}): {len(text)} -> {len(translated)} 字符")
            
        except Exception as ex:
            logger.error(f"翻译失败: {ex}")
            self._show_message(f"翻译失败: {ex}", is_error=True)
        
        finally:
            self.is_translating = False
            self.translate_btn.disabled = not bool((self.input_text.value or "").strip())
            self.progress_ring.visible = False
            self._safe_update()
    
    def _get_active_glossary(self) -> list[tuple[str, str]]:
        if not bool(self.config_service.get_config_value("translation_glossary_enabled", True)):
            return []
        raw = self.config_service.get_config_value("translation_glossary_text", "") or ""
        return parse_glossary_text(raw)

    def _sync_glossary_to_service(self) -> None:
        self.ai_service.set_glossary(self._get_active_glossary())

    def _get_glossary_btn_label(self) -> str:
        enabled = bool(self.config_service.get_config_value("translation_glossary_enabled", True))
        entries = parse_glossary_text(self.config_service.get_config_value("translation_glossary_text", "") or "")
        if not entries:
            return "术语词典"
        return f"术语词典 ({len(entries)})" if enabled else f"术语词典 (已停用 {len(entries)})"

    def _open_glossary_dialog(self, e=None) -> None:
        """打开自定义翻译术语词典配置弹窗。"""
        enabled_sw = workspace_switch(
            label="启用自定义术语词典（同时作用于文本翻译与视频字幕 AI 翻译）",
            value=bool(self.config_service.get_config_value("translation_glossary_enabled", True)),
        )
        glossary_field = workspace_text_field(
            label="词典规则（每行一条：原文 = 期望译文）",
            hint_text="例如：\nAlice = 艾丽丝\nMTools = 妙具工具箱\nTransformer -> 变换器模型",
            value=self.config_service.get_config_value("translation_glossary_text", "") or "",
            multiline=True,
            min_lines=8,
            max_lines=14,
            width=480,
        )

        def _close(_e=None) -> None:
            from utils.lifecycle import close_dialog
            close_dialog(self._page, dlg)

        def _save(_e=None) -> None:
            raw_val = glossary_field.value or ""
            self.config_service.set_config_value("translation_glossary_enabled", bool(enabled_sw.value))
            self.config_service.set_config_value("translation_glossary_text", raw_val)
            self._sync_glossary_to_service()
            self.glossary_btn.content = self._get_glossary_btn_label()
            from utils.lifecycle import close_dialog
            close_dialog(self._page, dlg)
            cnt = len(parse_glossary_text(raw_val))
            self._show_message(f"已保存术语词典（共 {cnt} 条有效规则）")
            self._safe_update()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("翻译术语词典", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=500,
                content=ft.Column(
                    controls=[
                        enabled_sw,
                        ft.Text(
                            "支持 `=`、`->`、`:` 分隔原文与期望译文，以 `#` 开头的行为注释。",
                            size=12,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        ),
                        glossary_field,
                    ],
                    tight=True,
                    spacing=8,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=_close),
                ft.FilledButton("保存词典", on_click=_save),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._page.show_dialog(dlg)

    def _convert_lang_code(self, code: str) -> str:
        """转换语言代码为 AI 服务支持的格式。"""
        mapping = {
            "zh-Hans": "zh",
            "zh-Hant": "zh",
            "en": "en",
            "ja": "ja",
            "ko": "ko",
            "fr": "fr",
            "de": "de",
            "es": "es",
            "it": "it",
            "pt": "pt",
            "ru": "ru",
        }
        return mapping.get(code, code)
    
    async def _on_copy(self, e) -> None:
        """复制翻译结果。"""
        text = self.output_text.value
        if text:
            await ft.Clipboard().set(text)
            self._show_message("已复制到剪贴板")
    
    def _show_message(self, message: str, is_error: bool = False) -> None:
        """显示消息提示。"""
        snackbar = ft.SnackBar(
            content=ft.Text(message),
            bgcolor=ft.Colors.ERROR if is_error else None,
            duration=3000,
        )
        self._page.show_dialog(snackbar)
    
    def _safe_update(self) -> None:
        """安全更新页面。"""
        try:
            self._page.update()
        except Exception:
            pass
    
    def cleanup(self) -> None:
        """清理资源。"""
        pass
    
    def add_files(self, files: list) -> None:
        """处理拖放的文件。
        
        支持文本文件：.txt, .md, .json, .xml, .html, .csv, .log 等
        
        Args:
            files: 文件路径列表
        """
        from pathlib import Path
        
        # 支持的文本文件扩展名
        text_exts = {
            '.txt', '.md', '.markdown', '.json', '.xml', '.html', '.htm',
            '.csv', '.log', '.ini', '.cfg', '.conf', '.yaml', '.yml',
            '.srt', '.vtt', '.ass', '.lrc',  # 字幕文件
            '.py', '.js', '.ts', '.java', '.c', '.cpp', '.h', '.cs',  # 代码文件
            '.css', '.sql', '.sh', '.bat', '.ps1',
        }
        
        # 收集所有文件
        all_files = []
        for f in files:
            path = Path(f) if not isinstance(f, Path) else f
            if path.is_dir():
                for item in path.iterdir():
                    if item.is_file():
                        all_files.append(item)
            else:
                all_files.append(path)
        
        # 过滤支持的文件
        supported_files = [f for f in all_files if f.suffix.lower() in text_exts]
        
        if not supported_files:
            self._show_message("请拖放文本文件（.txt, .md 等）", is_error=True)
            return
        
        # 只处理第一个文件
        file_path = supported_files[0]
        
        try:
            # 尝试多种编码读取文件
            content = None
            encodings = ['utf-8', 'gbk', 'gb2312', 'utf-16', 'latin-1']
            
            for encoding in encodings:
                try:
                    with open(file_path, 'r', encoding=encoding) as f:
                        content = f.read()
                    break
                except (UnicodeDecodeError, UnicodeError):
                    continue
            
            if content is None:
                self._show_message(f"无法读取文件：编码不支持", is_error=True)
                return
            
            # 限制文本长度（避免翻译过长文本）
            max_chars = 10000
            if len(content) > max_chars:
                content = content[:max_chars]
                self._show_message(f"文件内容过长，已截取前 {max_chars} 字符")
            
            # 设置到输入框
            self.input_text.value = content
            self._update_char_count()
            self.translate_btn.disabled = False
            self._safe_update()
            
            self._show_message(f"已导入: {file_path.name}")
            
        except Exception as e:
            logger.error(f"读取文件失败: {e}")
            self._show_message(f"读取文件失败: {e}", is_error=True)

