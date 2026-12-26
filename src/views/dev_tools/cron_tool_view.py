# -*- coding: utf-8 -*-
"""Cron表达式工具视图模块。

提供Cron表达式解析、生成和执行时间预测功能。
"""

from datetime import datetime
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY
from components.workspace_ui import (
    StructuredResultPanel,
    metric_card,
    result_list_tile,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_text_field,
)
from croniter import croniter

from constants import PADDING_MEDIUM, PADDING_SMALL


class CronToolView(ft.Container):
    """Cron表达式工具视图类。"""
    
    # 常用的Cron表达式模板
    TEMPLATES = {
        "每分钟": "* * * * *",
        "每小时": "0 * * * *",
        "每天凌晨": "0 0 * * *",
        "每天中午": "0 12 * * *",
        "每周一": "0 0 * * 1",
        "每月1号": "0 0 1 * *",
        "每年1月1号": "0 0 1 1 *",
        "工作日9点": "0 9 * * 1-5",
        "每15分钟": "*/15 * * * *",
        "每6小时": "0 */6 * * *",
    }
    
    def __init__(
        self,
        page: ft.Page,
        on_back: Optional[Callable] = None
    ):
        super().__init__()
        self._page = page
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 控件引用
        self.cron_input = ft.Ref[ft.TextField]()
        self.template_dropdown = ft.Ref[ft.Dropdown]()
        self.result_panel: Optional[StructuredResultPanel] = None

        self._build_ui()
    
    def _build_ui(self):
        # 标题栏
        header = tool_header('Cron 表达式工具', "", lambda _: self._on_back_click(), actions=[ft.IconButton(
                    icon=ft.Icons.HELP_OUTLINE,
                    tooltip="使用说明",
                    on_click=self._show_help,
                )])
        
        # 操作栏
        operation_bar = ft.Row(
            controls=[
                workspace_text_field(
                    ref=self.cron_input,
                    key="cron_input",
                    label="Cron 表达式",
                    hint_text="* * * * *",
                    width=240,
                    text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY),
                    on_change=lambda _: self._parse(None, quiet=True),
                    on_submit=self._parse,
                ),
                workspace_dropdown(
                    ref=self.template_dropdown,
                    label="常用模板",
                    width=180,
                    options=[ft.dropdown.Option(k) for k in self.TEMPLATES.keys()],
                    hint_text="选择模板...",
                    on_select=self._on_template_select,
                ),
                ft.FilledButton(
                    content="解析",
                    icon=ft.Icons.PLAY_ARROW,
                    on_click=self._parse,
                ),
                ft.OutlinedButton(
                    content="清空",
                    icon=ft.Icons.CLEAR,
                    on_click=self._clear,
                ),
            ],
            spacing=PADDING_SMALL,
            wrap=True,
        )

        self.result_panel = StructuredResultPanel(
            "字段解析与未来 10 次执行时间",
            empty_icon=ft.Icons.SCHEDULE_ROUNDED,
            empty_title="输入或选择 Cron 模板实时预测执行时间",
            expand=True,
        )

        info_card = ft.Row([
            ft.Text('* * * * *', size=13, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY),
            ft.Text('分 · 时 · 日 · 月 · 周', size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ft.Text('例：0 9 * * 1-5（工作日 09:00）', size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ], wrap=True, spacing=12)
        self.content = ft.Column(
            controls=[
                header,
                operation_bar,
                info_card,
                self.result_panel,
            ],
            spacing=8,
            expand=True,
        )
    
    def _on_template_select(self, e):
        """选择模板时自动填充并立即解析表达式。"""
        template_name = self.template_dropdown.current.value
        if template_name and template_name in self.TEMPLATES:
            self.cron_input.current.value = self.TEMPLATES[template_name]
            self.cron_input.current.update()
            self._parse(None, quiet=True)

    def _parse(self, e, quiet: bool = False):
        """解析Cron表达式。"""
        cron_expr = (self.cron_input.current.value or "").strip()

        if not cron_expr:
            if quiet:
                self.result_panel.set_empty()
                try:
                    self.update()
                except Exception:
                    pass
            else:
                self._show_snack("请输入 Cron 表达式", error=True)
            return

        try:
            base_time = datetime.now()
            cron = croniter(cron_expr, base_time)
            fields = cron_expr.split()
            desc = self._generate_description(cron_expr)
            weekdays_zh = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

            field_cards = []
            if len(fields) >= 5:
                for lbl, val in zip(("分钟", "小时", "日期", "月份", "星期"), fields[:5]):
                    field_cards.append(metric_card(lbl, val, min_width=88))

            tiles: list[ft.Control] = []
            raw_lines = [f"Cron: {cron_expr}", desc, ""]
            for i in range(1, 11):
                next_time = cron.get_next(datetime)
                ts_str = next_time.strftime("%Y-%m-%d %H:%M:%S")
                wk_str = weekdays_zh[next_time.weekday()]
                delta_sec = max(0, int((next_time - base_time).total_seconds()))
                if delta_sec < 3600:
                    rel = f"{delta_sec // 60} 分钟后"
                elif delta_sec < 86400:
                    rel = f"{delta_sec // 3600} 小时 {(delta_sec % 3600) // 60} 分后"
                else:
                    rel = f"{delta_sec // 86400} 天后"
                raw_lines.append(f"{i:2d}. {ts_str} ({wk_str})")
                tiles.append(
                    result_list_tile(
                        ts_str,
                        index=i,
                        meta=f"{wk_str} · {rel}",
                        copy_value=ts_str,
                    )
                )

            sections: list[ft.Control] = []
            if field_cards:
                sections.append(ft.Row(field_cards, spacing=8, run_spacing=6, wrap=True))
            sections.append(ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH))
            self.result_panel.set_sections(
                sections,
                raw_text="\n".join(raw_lines),
                badge=desc.replace("执行规则: ", ""),
            )
            try:
                self.update()
            except Exception:
                pass
            if not quiet:
                self._show_snack("解析成功")

        except Exception as e:
            if quiet and len(cron_expr.split()) < 5:
                return
            self.result_panel.set_message(f"表达式无效 ({cron_expr}): {e}（标准 5 字段格式：分 时 日 月 周）", tone="error")
            try:
                self.update()
            except Exception:
                pass
            if not quiet:
                self._show_snack(f"错误: {str(e)}", error=True)
    
    def _generate_description(self, cron_expr: str) -> str:
        """生成Cron表达式的人类可读描述。"""
        fields = cron_expr.split()
        if len(fields) < 5:
            return "表达式格式不完整"
        
        minute, hour, day, month, weekday = fields[:5]
        
        desc = "执行规则: "
        
        # 简单的规则识别（仅在 day/month/weekday 均为 * 时描述为每小时/每天）
        all_date_wild = day == "*" and month == "*" and weekday == "*"
        if cron_expr == "* * * * *":
            return "执行规则: 每分钟执行一次"
        elif minute == "0" and hour == "*" and all_date_wild:
            return "执行规则: 每小时整点执行"
        elif minute == "0" and hour == "0" and all_date_wild:
            return "执行规则: 每天凌晨0点执行"
        elif minute == "0" and hour == "12" and all_date_wild:
            return "执行规则: 每天中午12点执行"
        elif "*/15" in minute and hour == "*" and all_date_wild:
            return "执行规则: 每15分钟执行一次"
        elif weekday == "1-5" and day == "*" and month == "*":
            return f"执行规则: 每个工作日 {hour}:{minute} 执行"
        elif weekday != "*" and day == "*" and month == "*":
            return f"执行规则: 每周{weekday} {hour}:{minute} 执行"
        elif day != "*" and month == "*" and weekday == "*":
            return f"执行规则: 每月{day}日 {hour}:{minute} 执行"
        elif day != "*" and month != "*" and weekday == "*":
            return f"执行规则: 每年{month}月{day}日 {hour}:{minute} 执行"
        else:
            return "执行规则: 自定义时间规则"
    
    def _clear(self, e):
        self.cron_input.current.value = ""
        self.result_panel.set_empty()
        self.template_dropdown.current.value = None
        try:
            self.update()
        except Exception:
            pass
    
    async def _copy_text(self, text: str):
        if not text:
            self._show_snack("没有可复制的内容", error=True)
            return
        await ft.Clipboard().set(text)
        self._show_snack("已复制到剪贴板")
    
    def _on_back_click(self):
        if self.on_back:
            self.on_back()
    
    def _show_help(self, e):
        """显示使用说明。"""
        help_text = """
**Cron 表达式工具使用说明**

**功能说明：**
- 解析 Cron 表达式
- 预测未来执行时间
- 提供常用模板快速生成

**Cron 表达式格式：**

```
* * * * *
│ │ │ │ │
│ │ │ │ └─ 星期 (0-7, 0和7都表示周日)
│ │ │ └─── 月份 (1-12)
│ │ └───── 日期 (1-31)
│ └─────── 小时 (0-23)
└───────── 分钟 (0-59)
```

**特殊字符：**
- ***** : 任意值
- **,** : 列举值，如 1,3,5
- **-** : 范围，如 1-5
- **/** : 间隔，如 */15（每15分钟）

**使用步骤：**
1. 输入 Cron 表达式，或从模板中选择
2. 点击"解析"
3. 查看执行规则和未来执行时间

**常用示例：**

- `* * * * *` - 每分钟
- `0 * * * *` - 每小时
- `0 0 * * *` - 每天凌晨0点
- `0 9 * * 1-5` - 工作日早上9点
- `*/15 * * * *` - 每15分钟
- `0 0 1 * *` - 每月1号凌晨
- `0 0 * * 0` - 每周日凌晨

**提示：**
- Linux/Unix 标准 Cron 格式为 5 个字段
- 某些系统支持 6 个字段（增加秒）或 7 个字段（增加年份）
- 本工具支持标准 5 字段格式
        """
        
        dialog = workspace_dialog(
            self._page,
            title="Cron 表达式说明",
            icon=ft.Icons.HELP_OUTLINE,
            width=520,
            height=420,
            content=ft.Column(
                controls=[
                    ft.Markdown(
                        help_text,
                        selectable=True,
                        extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                        code_theme="atom-one-dark",
                    ),
                ],
                scroll=ft.ScrollMode.AUTO,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.FilledButton("关闭", on_click=lambda _: self._page.pop_dialog()),
            ],
        )

        self._page.show_dialog(dialog)
    
    def _show_snack(self, message: str, error: bool = False):
        snackbar = ft.SnackBar(
            content=ft.Text(message),
            bgcolor=ft.Colors.RED_400 if error else ft.Colors.GREEN_400,
        )
        self._page.show_dialog(snackbar)
    
    def cleanup(self) -> None:
        """清理视图资源，释放内存。"""
        import gc
        # 清除回调引用，打破循环引用
        self.on_back = None
        # 清除 UI 内容
        self.content = None
        gc.collect()
