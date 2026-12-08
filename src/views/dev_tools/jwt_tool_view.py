# -*- coding: utf-8 -*-
"""JWT 工具视图模块。

提供 JWT 解析、验证功能。
"""

import base64
import hashlib
import hmac
import json
from datetime import datetime
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY
from components.workspace_ui import ResizableSplitRow, status_pill, tool_header, workspace_panel, workspace_text_field

from constants import PADDING_MEDIUM, PADDING_SMALL


class JwtToolView(ft.Container):
    """JWT 工具视图类。"""
    
    def __init__(
        self,
        page: ft.Page,
        on_back: Optional[Callable] = None
    ):
        """初始化 JWT 工具视图。
        
        Args:
            page: Flet 页面对象
            on_back: 返回回调函数（可选）
        """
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
        self.jwt_input = ft.Ref[ft.TextField]()
        self.header_output = ft.Ref[ft.TextField]()
        self.payload_output = ft.Ref[ft.TextField]()
        self.signature_output = ft.Ref[ft.TextField]()
        self.secret_input = ft.Ref[ft.TextField]()
        self.exp_pill = status_pill("等待粘贴 Token", tone="neutral")
        self.sig_pill = status_pill("未验签", tone="neutral")

        self._build_ui()

    def _build_ui(self):
        """构建用户界面。"""
        # 标题栏
        header = tool_header(
            "JWT 工具",
            "",
            lambda _: self._on_back_click(),
            actions=[
                self.exp_pill,
                self.sig_pill,
                ft.IconButton(
                    icon=ft.Icons.HELP_OUTLINE,
                    tooltip="使用说明",
                    on_click=self._show_help,
                ),
            ],
        )

        # JWT 输入区（粘贴即自动解码，支持 HMAC 验签与重签）
        jwt_input_section = ft.Column(
            controls=[
                ft.Text("JWT Token（粘贴即自动解析）", weight=ft.FontWeight.BOLD, size=14),
                ft.Container(
                    content=workspace_text_field(
                        ref=self.jwt_input,
                        key="jwt_input",
                        multiline=True,
                        min_lines=4,
                        hint_text="粘贴完整的 eyJ... JWT Token 即时解析 Header / Payload / 过期状态…",
                        text_size=13,
                        on_change=lambda _: self._parse_jwt(None, quiet=True),
                    ),
                    border=ft.Border.all(1, ft.Colors.OUTLINE),
                    border_radius=8,
                    padding=PADDING_SMALL,
                ),
                workspace_text_field(
                    ref=self.secret_input,
                    label="HMAC 密钥 Secret（可选，用于 HS256/384/512 验签或重签）",
                    hint_text="输入密钥即时校验签名真伪，或修改右侧 JSON 后重新签发",
                    password=True,
                    can_reveal_password=True,
                    on_change=lambda _: self._parse_jwt(None, quiet=True),
                ),
                ft.Row(
                    controls=[
                        ft.Button(
                            content="解析",
                            icon=ft.Icons.LOCK_OPEN,
                            on_click=self._parse_jwt,
                        ),
                        ft.OutlinedButton(
                            content="重新签发",
                            icon=ft.Icons.EDIT_NOTE,
                            tooltip="根据右侧编辑后的 Header / Payload 与上方 Secret 生成新 Token",
                            on_click=self._resign_jwt,
                        ),
                        ft.OutlinedButton(
                            content="清空",
                            icon=ft.Icons.CLEAR,
                            on_click=self._clear_all,
                        ),
                    ],
                    spacing=PADDING_SMALL,
                    wrap=True,
                ),
            ],
            spacing=6,
        )

        # Header 显示（支持直接编辑后重新签发）
        header_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Text("Header (可编辑重签)", weight=ft.FontWeight.BOLD, size=14),
                        ft.Container(expand=True),
                        ft.IconButton(
                            icon=ft.Icons.COPY,
                            icon_size=16,
                            tooltip="复制 Header",
                            on_click=lambda _: self._page.run_task(self._copy_text, self.header_output.current.value),
                        ),
                    ],
                ),
                ft.Container(
                    content=workspace_text_field(
                        ref=self.header_output,
                        multiline=True,
                        min_lines=4,
                        text_size=12,
                        text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY),
                    ),
                    border=ft.Border.all(1, ft.Colors.OUTLINE),
                    border_radius=8,
                    padding=PADDING_SMALL,
                    bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
                ),
            ],
            spacing=4,
        )

        # Payload 显示（支持直接编辑后重新签发）
        payload_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Text("Payload (载荷与时间注释)", weight=ft.FontWeight.BOLD, size=14),
                        ft.Container(expand=True),
                        ft.IconButton(
                            icon=ft.Icons.COPY,
                            icon_size=16,
                            tooltip="复制 Payload",
                            on_click=lambda _: self._page.run_task(self._copy_text, self.payload_output.current.value),
                        ),
                    ],
                ),
                ft.Container(
                    content=workspace_text_field(
                        ref=self.payload_output,
                        multiline=True,
                        min_lines=8,
                        text_size=12,
                        text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY),
                    ),
                    border=ft.Border.all(1, ft.Colors.OUTLINE),
                    border_radius=8,
                    padding=PADDING_SMALL,
                    bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
                ),
            ],
            spacing=4,
        )

        # Signature 显示
        signature_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Text("Signature (签名)", weight=ft.FontWeight.BOLD, size=14),
                        ft.Container(expand=True),
                        ft.IconButton(
                            icon=ft.Icons.COPY,
                            icon_size=16,
                            tooltip="复制签名",
                            on_click=lambda _: self._page.run_task(self._copy_text, self.signature_output.current.value),
                        ),
                    ],
                ),
                ft.Container(
                    content=workspace_text_field(
                        ref=self.signature_output,
                        multiline=True,
                        min_lines=2,
                        read_only=True,
                        text_size=12,
                        text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY),
                    ),
                    border=ft.Border.all(1, ft.Colors.OUTLINE),
                    border_radius=8,
                    padding=PADDING_SMALL,
                    bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
                ),
            ],
            spacing=4,
        )
        
        jwt_input_section.expand = True
        jwt_input_section.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
        jwt_input_section.controls[1].expand = True
        token_field = self.jwt_input.current
        token_field.expand = True
        token_field.fit_parent_size = True
        token_field.min_lines = token_field.max_lines = None
        for section in (header_section, payload_section, signature_section):
            section.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
        for section, weight in [(header_section, 1), (payload_section, 2), (signature_section, 1)]:
            section.expand = weight
            editor = section.controls[1]
            editor.expand = True
            editor.content.expand = True
            editor.content.fit_parent_size = True
            editor.content.min_lines = editor.content.max_lines = None
        self.content = ft.Column([
            header,
            ResizableSplitRow(
                workspace_panel(jwt_input_section, expand=True),
                workspace_panel(
                    ft.Column(
                        [header_section, payload_section, signature_section],
                        expand=True,
                        spacing=8,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                    expand=True,
                ),
                page=self._page,
                initial_ratio=0.45,
            ),
        ], expand=True, spacing=10)

    def apply_handoff_text(self, text: str) -> None:
        if self.jwt_input.current and text:
            self.jwt_input.current.value = text.strip()
            self._parse_jwt(None, quiet=True)

    @staticmethod
    def _encode_base64url(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    def _set_pill(self, target: ft.Container, text: str, tone: str) -> None:
        p = status_pill(text, tone=tone)
        target.bgcolor = p.bgcolor
        target.content = p.content

    def _parse_jwt(self, e, quiet: bool = False):
        """解析 JWT Token 并实时校验过期时间与 HMAC 签名。"""
        jwt_token = (self.jwt_input.current.value or "").strip()
        if not jwt_token:
            if quiet:
                self._set_pill(self.exp_pill, "等待粘贴 Token", "neutral")
                self._set_pill(self.sig_pill, "未验签", "neutral")
                return
            self._show_snack("请输入 JWT Token", error=True)
            return

        try:
            parts = jwt_token.split(".")
            if len(parts) != 3:
                if not quiet:
                    self._show_snack("无效的 JWT 格式（应该有三部分）", error=True)
                return

            header_decoded = self._decode_base64url(parts[0])
            header_json = json.loads(header_decoded)
            self.header_output.current.value = json.dumps(header_json, indent=2, ensure_ascii=False)

            payload_decoded = self._decode_base64url(parts[1])
            payload_json = json.loads(payload_decoded)
            self.payload_output.current.value = self._format_payload(payload_json)
            self.signature_output.current.value = parts[2]

            # 更新顶部过期状态徽章
            if "exp" in payload_json:
                try:
                    exp_dt = datetime.fromtimestamp(int(payload_json["exp"]))
                    diff_sec = (exp_dt - datetime.now()).total_seconds()
                    if diff_sec < 0:
                        hrs = abs(diff_sec) / 3600
                        self._set_pill(self.exp_pill, f"已过期 {hrs:.1f}h" if hrs < 48 else f"已过期 {hrs/24:.0f}天", "error")
                    else:
                        mins = diff_sec / 60
                        self._set_pill(self.exp_pill, f"有效 · 剩 {mins:.0f}分" if mins < 120 else f"有效 · 剩 {mins/60:.1f}h", "success")
                except Exception:
                    self._set_pill(self.exp_pill, "exp 格式异常", "warning")
            else:
                self._set_pill(self.exp_pill, "长期有效 (无 exp)", "info")

            # 可选 HMAC 验签
            secret = (self.secret_input.current.value or "") if self.secret_input.current else ""
            alg = str(header_json.get("alg") or "").upper()
            hmac_map = {"HS256": hashlib.sha256, "HS384": hashlib.sha384, "HS512": hashlib.sha512}
            if secret and alg in hmac_map:
                signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
                expected_sig = self._encode_base64url(hmac.new(secret.encode("utf-8"), signing_input, hmac_map[alg]).digest())
                if hmac.compare_digest(expected_sig, parts[2]):
                    self._set_pill(self.sig_pill, f"✓ {alg} 验签通过", "success")
                else:
                    self._set_pill(self.sig_pill, f"✗ {alg} 签名不匹配", "error")
            elif secret:
                self._set_pill(self.sig_pill, f"仅支持 HS* 验签 ({alg})", "warning")
            else:
                self._set_pill(self.sig_pill, f"算法 {alg or '-'}", "neutral")

            try:
                self.update()
            except Exception:
                pass
            if not quiet:
                self._show_snack("JWT 解析成功")
        except Exception as ex:
            if not quiet:
                self._show_snack(f"解析失败: {str(ex)}", error=True)

    def _resign_jwt(self, e=None) -> None:
        """根据右侧编辑后的 Header / Payload JSON 与 Secret 重新签发 JWT。"""
        secret = (self.secret_input.current.value or "") if self.secret_input.current else ""
        if not secret:
            self._show_snack("请先输入 HMAC Secret 密钥再执行重新签发", error=True)
            return
        try:
            hdr_raw = (self.header_output.current.value or "").strip() or '{"alg": "HS256", "typ": "JWT"}'
            pay_raw = (self.payload_output.current.value or "").split("\n==================================================")[0].strip() or "{}"
            hdr_obj = json.loads(hdr_raw)
            pay_obj = json.loads(pay_raw)
            alg = str(hdr_obj.get("alg") or "HS256").upper()
            hmac_map = {"HS256": hashlib.sha256, "HS384": hashlib.sha384, "HS512": hashlib.sha512}
            if alg not in hmac_map:
                hdr_obj["alg"] = "HS256"
                alg = "HS256"
            b_hdr = self._encode_base64url(json.dumps(hdr_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
            b_pay = self._encode_base64url(json.dumps(pay_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
            sig = self._encode_base64url(hmac.new(secret.encode("utf-8"), f"{b_hdr}.{b_pay}".encode("ascii"), hmac_map[alg]).digest())
            new_token = f"{b_hdr}.{b_pay}.{sig}"
            self.jwt_input.current.value = new_token
            self._parse_jwt(None, quiet=True)
            self._page.run_task(self._copy_text, new_token)
        except Exception as exc:
            self._show_snack(f"重新签发失败: {exc}", error=True)
    
    def _decode_base64url(self, data: str) -> str:
        """解码 Base64URL 编码的数据。"""
        # JWT 使用 Base64URL 编码，需要添加填充
        padding = 4 - len(data) % 4
        if padding != 4:
            data += '=' * padding
        
        # Base64URL 使用 - 和 _ 代替 + 和 /
        data = data.replace('-', '+').replace('_', '/')
        
        return base64.b64decode(data).decode('utf-8')
    
    def _format_payload(self, payload: dict) -> str:
        """格式化 Payload，解析时间戳等。"""
        from datetime import datetime
        
        formatted_lines = []
        formatted_lines.append(json.dumps(payload, indent=2, ensure_ascii=False))
        formatted_lines.append("\n" + "="*50)
        formatted_lines.append("时间戳解析:")
        formatted_lines.append("="*50 + "\n")
        
        # 常见的时间戳字段
        time_fields = ['iat', 'exp', 'nbf', 'auth_time']
        
        for field in time_fields:
            if field in payload:
                try:
                    timestamp = int(payload[field])
                    dt = datetime.fromtimestamp(timestamp)
                    field_name = {
                        'iat': 'Issued At (签发时间)',
                        'exp': 'Expiration Time (过期时间)',
                        'nbf': 'Not Before (生效时间)',
                        'auth_time': 'Auth Time (认证时间)',
                    }.get(field, field)
                    
                    formatted_lines.append(f"{field_name}:")
                    formatted_lines.append(f"  {dt.strftime('%Y-%m-%d %H:%M:%S')}")
                    
                    # 检查是否过期
                    if field == 'exp':
                        now = datetime.now()
                        if dt < now:
                            formatted_lines.append(f"  ⚠️ 已过期")
                        else:
                            delta = dt - now
                            hours = delta.total_seconds() / 3600
                            if hours < 24:
                                formatted_lines.append(f"  ✓ 剩余 {hours:.1f} 小时")
                            else:
                                days = hours / 24
                                formatted_lines.append(f"  ✓ 剩余 {days:.1f} 天")
                    formatted_lines.append("")
                except Exception:
                    pass
        
        return '\n'.join(formatted_lines)
    
    def _clear_all(self, e):
        """清空所有内容。"""
        self.jwt_input.current.value = ""
        self.header_output.current.value = ""
        self.payload_output.current.value = ""
        self.signature_output.current.value = ""
        self.update()
    
    async def _copy_text(self, text: str):
        """复制文本到剪贴板。"""
        if not text:
            self._show_snack("没有可复制的内容", error=True)
            return
        
        await ft.Clipboard().set(text)
        self._show_snack("已复制到剪贴板")
    
    def _on_back_click(self):
        """返回按钮点击事件。"""
        if self.on_back:
            self.on_back()
    
    def _show_help(self, e):
        """显示使用说明。"""
        help_text = """
**JWT 工具使用说明**

**功能：**
- 解析 JWT Token
- 查看 Header、Payload、Signature
- 自动解析时间戳字段
- 检查 Token 是否过期

**JWT 结构：**
JWT 由三部分组成，用点 (.) 分隔：
```
Header.Payload.Signature
```

**常见字段：**
- **iat**: Issued At - 签发时间
- **exp**: Expiration Time - 过期时间
- **nbf**: Not Before - 生效时间
- **sub**: Subject - 主题（用户 ID）
- **iss**: Issuer - 签发者
- **aud**: Audience - 受众

**使用步骤：**
1. 粘贴 JWT Token
2. 点击"解析 JWT"
3. 查看解析结果

**注意：**
此工具仅用于解析和查看 JWT 内容，
不进行签名验证。请勿在生产环境中
仅依赖客户端验证。
        """
        
        dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text("使用说明"),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        ft.Markdown(
                            help_text,
                            selectable=True,
                            extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                        ),
                    ],
                    scroll=ft.ScrollMode.AUTO,
                ),
                width=500,
                height=450,
            ),
            actions=[
                ft.TextButton("关闭", on_click=lambda _: self._page.pop_dialog()),
            ],
        )
        
        self._page.show_dialog(dialog)
    
    def _show_snack(self, message: str, error: bool = False):
        """显示提示消息。"""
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
