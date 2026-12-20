# -*- coding: utf-8 -*-
"""Nginx 与 Docker Compose 配置生成及离线体检服务。

仅依赖 Python 标准库与 PyYAML，提供常用配置模板生成、语法/安全/最佳实践审计、
跨服务宿主机端口冲突检测（含端口段与 host_ip 绑定格式）以及路由/服务拓扑提取。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import yaml

NGINX_TEMPLATES: dict[str, dict[str, str]] = {
    "reverse_proxy": {
        "label": "反向代理",
        "description": "标准 HTTP 反向代理（透传 Host/Real-IP/X-Forwarded-Proto 与上传限制）",
    },
    "https_static": {
        "label": "HTTPS 静态站点",
        "description": "HTTP 自动跳转 HTTPS，TLS 1.2/1.3、HSTS、安全响应头与静态缓存",
    },
    "websocket": {
        "label": "WebSocket 代理",
        "description": "支持 HTTP/1.1 Upgrade 握手与长连接超时的 WS/WSS 反向代理",
    },
    "load_balance": {
        "label": "负载均衡",
        "description": "upstream 多节点轮询（支持逗号分隔多后端）与被动健康摘除",
    },
    "spa_history": {
        "label": "SPA 前端路由",
        "description": "Vue/React History 模式回退 index.html 与静态资源缓存",
    },
}

COMPOSE_TEMPLATES: dict[str, dict[str, str]] = {
    "web_db_redis": {
        "label": "Web + Postgres + Redis",
        "description": "常见全栈三件套，含健康检查、命名卷与独立桥接网络",
    },
    "python_app": {
        "label": "Python 服务",
        "description": "FastAPI/Flask 等 Python 应用容器化模板，含健康检查与非 root 提示",
    },
    "nginx_gateway": {
        "label": "Nginx 网关",
        "description": "Nginx 反向代理网关 + 后端应用双容器内网互联",
    },
    "local_llm": {
        "label": "本地 LLM 推理",
        "description": "llama.cpp / OpenAI 兼容推理服务（含模型卷挂载与可选 GPU 预留）",
    },
}

_NGINX_PLACEHOLDER_SECRET = ("example", "changeme", "your_", "your-", "placeholder", "dummy", "xxxx", "<", "${")
_SECRET_KEY_RE = re.compile(r"(?i)(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)")
_DANGEROUS_MOUNTS = {
    "/": ("error", "挂载宿主机根目录 / 极度危险，容器逃逸可直接接管宿主机"),
    "/var/run/docker.sock": ("warn", "挂载 docker.sock 等同于赋予容器宿主机 Docker root 控制权"),
    "/etc": ("warn", "挂载宿主机 /etc 可能导致敏感配置泄露或被篡改"),
    "/proc": ("warn", "挂载宿主机 /proc 存在安全隔离风险"),
    "/sys": ("warn", "挂载宿主机 /sys 存在安全隔离风险"),
}
_DEFAULT_ENV_RE = re.compile(r"\$\{[^:}]+:-([^}]+)\}")
_PURE_ENV_RE = re.compile(r"\$\{[^}]+\}")


def _nginx_security_lines(*, with_hsts: bool) -> list[str]:
    lines = [
        "    server_tokens off;",
        "    add_header X-Content-Type-Options \"nosniff\" always;",
        "    add_header X-Frame-Options \"SAMEORIGIN\" always;",
        "    add_header Referrer-Policy \"strict-origin-when-cross-origin\" always;",
    ]
    if with_hsts:
        lines.append('    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;')
    return lines


def _nginx_gzip_lines() -> list[str]:
    return [
        "    gzip on;",
        "    gzip_min_length 1k;",
        "    gzip_comp_level 5;",
        "    gzip_types text/plain text/css application/json application/javascript text/xml application/xml image/svg+xml;",
    ]


def generate_nginx_config(
    template: str,
    *,
    server_name: str = "example.com",
    listen_port: int = 80,
    upstream: str = "127.0.0.1:8000",
    root: str = "/var/www/html",
    ssl_cert: str = "",
    ssl_key: str = "",
    enable_gzip: bool = True,
    enable_security_headers: bool = True,
) -> str:
    """根据模板与参数生成规范、可通过离线体检的 Nginx 配置。"""
    if template not in NGINX_TEMPLATES:
        raise ValueError(f"未知的 Nginx 模板：{template}")

    host = (server_name or "example.com").strip()
    port = int(listen_port or 80)
    up = (upstream or "127.0.0.1:8000").strip()
    doc_root = (root or "/var/www/html").strip()
    cert = (ssl_cert or f"/etc/letsencrypt/live/{host}/fullchain.pem").strip()
    key = (ssl_key or f"/etc/letsencrypt/live/{host}/privkey.pem").strip()

    def _with_scheme(addr: str) -> str:
        return addr if addr.startswith(("http://", "https://")) else f"http://{addr}"

    if template == "https_static":
        tls_port = 443 if port == 80 else port
        lines = [
            "server {",
            "    listen 80;",
            f"    server_name {host};",
            "    server_tokens off;",
            "    return 301 https://$host$request_uri;",
            "}",
            "",
            "server {",
            f"    listen {tls_port} ssl http2;",
            f"    server_name {host};",
            "",
            f"    ssl_certificate {cert};",
            f"    ssl_certificate_key {key};",
            "    ssl_protocols TLSv1.2 TLSv1.3;",
            "    ssl_prefer_server_ciphers on;",
            "    ssl_session_cache shared:SSL:10m;",
            "",
            f"    root {doc_root};",
            "    index index.html index.htm;",
            "    client_max_body_size 20m;",
        ]
        if enable_security_headers:
            lines.append("")
            lines.extend(_nginx_security_lines(with_hsts=True))
        if enable_gzip:
            lines.append("")
            lines.extend(_nginx_gzip_lines())
        lines.extend(
            [
                "",
                "    location / {",
                "        try_files $uri $uri/ =404;",
                "    }",
                "",
                "    location ~* \\.(?:css|js|jpg|jpeg|png|gif|ico|svg|woff2?)$ {",
                "        expires 30d;",
                '        add_header Cache-Control "public, immutable";',
                "    }",
                "}",
            ]
        )
        return "\n".join(lines) + "\n"

    if template == "load_balance":
        backends = [s.strip().removeprefix("http://").removeprefix("https://") for s in up.split(",") if s.strip()]
        if len(backends) == 1:
            base = backends[0]
            if ":" in base:
                bhost, bport = base.rsplit(":", 1)
                if bport.isdigit():
                    backends = [f"{bhost}:{bport}", f"{bhost}:{int(bport) + 1}"]
            else:
                backends = [base]
        lines = ["upstream app_backend {"]
        for srv in backends:
            lines.append(f"    server {srv} max_fails=3 fail_timeout=30s;")
        lines.extend(
            [
                "    keepalive 32;",
                "}",
                "",
                "server {",
                f"    listen {port};",
                f"    server_name {host};",
                "    client_max_body_size 20m;",
            ]
        )
        if enable_security_headers:
            lines.append("")
            lines.extend(_nginx_security_lines(with_hsts=False))
        if enable_gzip:
            lines.append("")
            lines.extend(_nginx_gzip_lines())
        lines.extend(
            [
                "",
                "    location / {",
                "        proxy_pass http://app_backend;",
                "        proxy_http_version 1.1;",
                '        proxy_set_header Connection "";',
                "        proxy_set_header Host $host;",
                "        proxy_set_header X-Real-IP $remote_addr;",
                "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
                "        proxy_set_header X-Forwarded-Proto $scheme;",
                "        proxy_connect_timeout 5s;",
                "        proxy_read_timeout 60s;",
                "    }",
                "}",
            ]
        )
        return "\n".join(lines) + "\n"

    if template == "websocket":
        target = _with_scheme(up)
        lines = [
            "map $http_upgrade $connection_upgrade {",
            "    default upgrade;",
            '    ""      close;',
            "}",
            "",
            "server {",
            f"    listen {port};",
            f"    server_name {host};",
            "    client_max_body_size 20m;",
        ]
        if enable_security_headers:
            lines.append("")
            lines.extend(_nginx_security_lines(with_hsts=False))
        lines.extend(
            [
                "",
                "    location / {",
                f"        proxy_pass {target};",
                "        proxy_http_version 1.1;",
                "        proxy_set_header Upgrade $http_upgrade;",
                "        proxy_set_header Connection $connection_upgrade;",
                "        proxy_set_header Host $host;",
                "        proxy_set_header X-Real-IP $remote_addr;",
                "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
                "        proxy_set_header X-Forwarded-Proto $scheme;",
                "        proxy_read_timeout 3600s;",
                "        proxy_send_timeout 3600s;",
                "    }",
                "}",
            ]
        )
        return "\n".join(lines) + "\n"

    if template == "spa_history":
        target = _with_scheme(up)
        lines = [
            "server {",
            f"    listen {port};",
            f"    server_name {host};",
            f"    root {doc_root};",
            "    index index.html;",
            "    client_max_body_size 20m;",
        ]
        if enable_security_headers:
            lines.append("")
            lines.extend(_nginx_security_lines(with_hsts=False))
        if enable_gzip:
            lines.append("")
            lines.extend(_nginx_gzip_lines())
        lines.extend(
            [
                "",
                "    location / {",
                "        try_files $uri $uri/ /index.html;",
                "    }",
                "",
                "    location /api/ {",
                f"        proxy_pass {target};",
                "        proxy_set_header Host $host;",
                "        proxy_set_header X-Real-IP $remote_addr;",
                "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
                "        proxy_set_header X-Forwarded-Proto $scheme;",
                "    }",
                "",
                "    location ~* \\.(?:js|css|png|jpg|jpeg|svg|woff2?)$ {",
                "        expires 30d;",
                '        add_header Cache-Control "public, immutable";',
                "    }",
                "}",
            ]
        )
        return "\n".join(lines) + "\n"

    # reverse_proxy
    target = _with_scheme(up)
    lines = [
        "server {",
        f"    listen {port};",
        f"    server_name {host};",
        "    client_max_body_size 20m;",
    ]
    if enable_security_headers:
        lines.append("")
        lines.extend(_nginx_security_lines(with_hsts=False))
    if enable_gzip:
        lines.append("")
        lines.extend(_nginx_gzip_lines())
    lines.extend(
        [
            "",
            "    location / {",
            f"        proxy_pass {target};",
            "        proxy_http_version 1.1;",
            "        proxy_set_header Host $host;",
            "        proxy_set_header X-Real-IP $remote_addr;",
            "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
            "        proxy_set_header X-Forwarded-Proto $scheme;",
            "        proxy_connect_timeout 10s;",
            "        proxy_read_timeout 60s;",
            "    }",
            "}",
        ]
    )
    return "\n".join(lines) + "\n"


def _strip_nginx_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:idx]
    return line


def _normalize_nginx_listen(raw: str) -> str:
    tokens = raw.split()
    if not tokens:
        return "80"
    addr = tokens[0]
    if addr.isdigit():
        return f"0.0.0.0:{addr}"
    return addr


@dataclass
class _NginxBlock:
    kind: str
    arg: str
    start_line: int
    directives: list[tuple[int, str]]
    children: list["_NginxBlock"]


def audit_nginx_config(config_text: str) -> dict[str, Any]:
    """离线审计 Nginx 配置：语法括号/分号、重复监听、安全头、TLS 与路由链提取。"""
    text = config_text or ""
    issues: list[dict[str, Any]] = []
    routes: list[dict[str, Any]] = []
    upstreams: list[dict[str, Any]] = []

    if not text.strip():
        return {
            "valid": False,
            "score": 0,
            "issues": [{"severity": "error", "line": 1, "message": "配置内容为空", "hint": "请先粘贴配置或从左侧模板生成"}],
            "routes": [],
            "upstreams": [],
        }

    # 第一遍：括号匹配与分号检查 + 块树构建
    root = _NginxBlock(kind="root", arg="", start_line=0, directives=[], children=[])
    stack: list[_NginxBlock] = [root]
    buf = ""
    buf_line = 0

    def _flush_directive(statement: str, line_no: int) -> None:
        clean = statement.strip()
        if not clean:
            return
        if not clean.endswith(";"):
            issues.append(
                {
                    "severity": "error",
                    "line": line_no,
                    "message": f"指令疑似缺少结尾分号：{clean[:56]}",
                    "hint": "Nginx 每条普通指令必须以 ';' 结尾",
                }
            )
            clean_val = clean
        else:
            clean_val = clean[:-1].strip()
        if clean_val:
            stack[-1].directives.append((line_no, clean_val))

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = _strip_nginx_comment(raw_line).strip()
        if not stripped:
            continue

        # 逐字符解析 '{', '}', ';'（忽略引号内字符）
        in_s = False
        in_d = False
        esc = False
        for ch in stripped:
            if esc:
                buf += ch
                esc = False
                continue
            if ch == "\\":
                buf += ch
                esc = True
                continue
            if ch == "'" and not in_d:
                in_s = not in_s
                buf += ch
                continue
            if ch == '"' and not in_s:
                in_d = not in_d
                buf += ch
                continue
            if in_s or in_d:
                buf += ch
                continue

            if ch == "{":
                header = buf.strip()
                parts = header.split(None, 1)
                kind = parts[0].lower() if parts else "block"
                arg = parts[1].strip() if len(parts) > 1 else ""
                blk = _NginxBlock(kind=kind, arg=arg, start_line=buf_line or lineno, directives=[], children=[])
                stack[-1].children.append(blk)
                stack.append(blk)
                buf = ""
                buf_line = 0
            elif ch == "}":
                if buf.strip():
                    _flush_directive(buf, buf_line or lineno)
                    buf = ""
                    buf_line = 0
                if len(stack) == 1:
                    issues.append(
                        {
                            "severity": "error",
                            "line": lineno,
                            "message": "多余的右花括号 '}'",
                            "hint": "请检查是否多写了闭合括号或缺少对应的 '{'",
                        }
                    )
                else:
                    stack.pop()
            elif ch == ";":
                buf += ";"
                _flush_directive(buf, buf_line or lineno)
                buf = ""
                buf_line = 0
            else:
                if not buf.strip():
                    buf_line = lineno
                buf += ch

        # 若本行结束仍留有未终结指令，且看起来是完整指令，立即报缺少分号
        if buf.strip():
            pending = buf.strip()
            low_p = pending.split(None, 1)[0].lower()
            block_heads = {"server", "location", "upstream", "http", "events", "stream", "map", "types", "if", "limit_except"}
            if low_p not in block_heads and not pending.endswith(("\\", "'", '"')):
                _flush_directive(pending, buf_line or lineno)
                buf = ""
                buf_line = 0

    if buf.strip():
        _flush_directive(buf, buf_line or len(text.splitlines()))
    while len(stack) > 1:
        unclosed = stack.pop()
        issues.append(
            {
                "severity": "error",
                "line": unclosed.start_line,
                "message": f"未闭合的 '{unclosed.kind}' 代码块（缺少 '}}'）",
                "hint": "请为对应的 '{' 补上闭合花括号 '}'",
            }
        )

    # 递归收集 http 内或顶层的 upstream 与 server
    def _collect(blk: _NginxBlock) -> tuple[list[_NginxBlock], list[_NginxBlock]]:
        servers: list[_NginxBlock] = []
        ups: list[_NginxBlock] = []
        for child in blk.children:
            if child.kind == "server":
                servers.append(child)
            elif child.kind == "upstream":
                ups.append(child)
            elif child.kind in ("http", "stream"):
                s, u = _collect(child)
                servers.extend(s)
                ups.extend(u)
        return servers, ups

    server_blocks, upstream_blocks = _collect(root)
    defined_upstreams: set[str] = set()
    for up in upstream_blocks:
        servers_in_up = [val.split(None, 1)[1].strip() for _, val in up.directives if val.lower().startswith("server ")]
        upstreams.append({"name": up.arg, "servers": servers_in_up})
        if up.arg:
            defined_upstreams.add(up.arg)

    global_server_tokens_off = any(
        val.lower().replace(" ", "") == "server_tokensoff" or re.match(r"(?i)^server_tokens\s+off$", val)
        for _, val in root.directives
    )
    for child in root.children:
        if child.kind == "http":
            if any(re.match(r"(?i)^server_tokens\s+off$", val) for _, val in child.directives):
                global_server_tokens_off = True

    seen_listeners: dict[tuple[str, str], int] = {}

    for srv in server_blocks:
        listens: list[tuple[int, str]] = []
        server_names: list[str] = []
        has_cert = False
        has_key = False
        has_hsts = False
        has_nosniff = False
        has_frame_opt = False
        has_server_tokens_off = global_server_tokens_off
        has_client_max_body = False
        has_tls_redirect = False
        is_tls = False

        for ln, val in srv.directives:
            low = val.lower()
            parts = val.split(None, 1)
            key = parts[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            if key == "listen":
                listens.append((ln, arg))
                if "ssl" in arg.lower().split():
                    is_tls = True
            elif key == "ssl" and arg.lower() == "on":
                is_tls = True
            elif key == "server_name":
                server_names.extend(arg.split())
            elif key == "ssl_certificate":
                has_cert = True
            elif key == "ssl_certificate_key":
                has_key = True
            elif key == "ssl_protocols":
                if re.search(r"\bTLSv1(?:\.0|\.1)?\b", arg) and "TLSv1.2" not in arg.replace("TLSv1.1", ""):
                    issues.append(
                        {
                            "severity": "warn",
                            "line": ln,
                            "message": f"使用了过时的 TLS 协议版本：{arg}",
                            "hint": "建议仅保留 TLSv1.2 TLSv1.3",
                        }
                    )
                elif re.search(r"\bTLSv1(?:\s|$)|\bTLSv1\.1\b", arg):
                    issues.append(
                        {
                            "severity": "warn",
                            "line": ln,
                            "message": f"ssl_protocols 包含不安全的旧版协议：{arg}",
                            "hint": "建议移除 TLSv1 与 TLSv1.1，仅启用 TLSv1.2 TLSv1.3",
                        }
                    )
            elif key == "server_tokens" and arg.lower() == "off":
                has_server_tokens_off = True
            elif key == "client_max_body_size":
                has_client_max_body = True
            elif key == "return" and "https://" in low:
                has_tls_redirect = True
            elif key == "add_header":
                if "strict-transport-security" in low:
                    has_hsts = True
                if "x-content-type-options" in low:
                    has_nosniff = True
                if "x-frame-options" in low:
                    has_frame_opt = True
            elif key == "autoindex" and arg.lower() == "on":
                issues.append(
                    {
                        "severity": "warn",
                        "line": ln,
                        "message": "启用了目录浏览（autoindex on）",
                        "hint": "生产环境建议关闭 autoindex 防止目录结构泄露",
                    }
                )

        eff_names = server_names or ["_"]
        eff_listens = [arg for _, arg in listens] or ["80"]
        listen_display = ", ".join(eff_listens)
        sname_display = " ".join(eff_names)

        # 重复 listen + server_name 检查
        for ln, larg in listens:
            norm_l = _normalize_nginx_listen(larg)
            for sn in eff_names:
                sig = (norm_l, sn.lower())
                if sig in seen_listeners:
                    issues.append(
                        {
                            "severity": "error",
                            "line": ln,
                            "message": f"重复的监听与域名组合：{larg} + {sn}（已在第 {seen_listeners[sig]} 行定义）",
                            "hint": "请合并到同一个 server 块或区分 listen 端口 / server_name",
                        }
                    )
                else:
                    seen_listeners[sig] = ln

        if is_tls:
            if not has_cert or not has_key:
                issues.append(
                    {
                        "severity": "error",
                        "line": srv.start_line,
                        "message": f"HTTPS server ({sname_display}) 缺少 ssl_certificate 或 ssl_certificate_key",
                        "hint": "请同时配置证书链与私钥路径",
                    }
                )
            if not has_hsts:
                issues.append(
                    {
                        "severity": "info",
                        "line": srv.start_line,
                        "message": f"HTTPS server ({sname_display}) 未设置 HSTS 响应头",
                        "hint": '建议添加 add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;',
                    }
                )

        is_redirect_only = has_tls_redirect and not srv.children
        if not is_redirect_only:
            if not has_server_tokens_off:
                issues.append(
                    {
                        "severity": "info",
                        "line": srv.start_line,
                        "message": f"server ({sname_display}) 未关闭 server_tokens",
                        "hint": "建议添加 server_tokens off; 隐藏 Nginx 版本号",
                    }
                )
            if not has_nosniff:
                issues.append(
                    {
                        "severity": "info",
                        "line": srv.start_line,
                        "message": f"server ({sname_display}) 缺少 X-Content-Type-Options 安全头",
                        "hint": '建议添加 add_header X-Content-Type-Options "nosniff" always;',
                    }
                )
            if not has_frame_opt:
                issues.append(
                    {
                        "severity": "info",
                        "line": srv.start_line,
                        "message": f"server ({sname_display}) 缺少 X-Frame-Options 安全头",
                        "hint": '建议添加 add_header X-Frame-Options "SAMEORIGIN" always;',
                    }
                )

        has_proxy_any = False
        srv_root = next((val.split(None, 1)[1].strip() for _, val in srv.directives if val.lower().startswith("root ")), "")

        for loc in srv.children:
            if loc.kind != "location":
                continue
            proxy_targets: list[tuple[int, str]] = []
            loc_target = ""
            has_host_hdr = False
            has_xff_hdr = False
            has_upgrade_hdr = False
            has_http11 = False
            for ln, val in loc.directives:
                parts = val.split(None, 1)
                key = parts[0].lower()
                arg = parts[1].strip() if len(parts) > 1 else ""
                if key == "proxy_pass":
                    proxy_targets.append((ln, arg))
                    loc_target = arg
                    has_proxy_any = True
                elif key in ("root", "alias") and not loc_target:
                    loc_target = f"{key} {arg}"
                elif key == "try_files" and not loc_target:
                    loc_target = f"static ({srv_root or 'root'})"
                elif key == "return" and not loc_target:
                    loc_target = f"return {arg}"
                elif key == "proxy_set_header":
                    hname = arg.split(None, 1)[0].lower() if arg else ""
                    if hname == "host":
                        has_host_hdr = True
                    elif hname in ("x-forwarded-for", "x-real-ip"):
                        has_xff_hdr = True
                    elif hname == "upgrade":
                        has_upgrade_hdr = True
                elif key == "proxy_http_version" and arg == "1.1":
                    has_http11 = True
                elif key == "autoindex" and arg.lower() == "on":
                    issues.append(
                        {
                            "severity": "warn",
                            "line": ln,
                            "message": f"location {loc.arg} 启用了 autoindex on",
                            "hint": "生产环境建议关闭目录列表",
                        }
                    )

            for ln, target in proxy_targets:
                if not has_host_hdr:
                    issues.append(
                        {
                            "severity": "warn",
                            "line": ln,
                            "message": f"location {loc.arg} 代理未设置 proxy_set_header Host",
                            "hint": "建议添加 proxy_set_header Host $host; 确保后端正确识别域名",
                        }
                    )
                if not has_xff_hdr:
                    issues.append(
                        {
                            "severity": "info",
                            "line": ln,
                            "message": f"location {loc.arg} 建议透传客户端 IP",
                            "hint": "建议添加 proxy_set_header X-Real-IP $remote_addr; 与 X-Forwarded-For",
                        }
                    )
                if has_upgrade_hdr and not has_http11:
                    issues.append(
                        {
                            "severity": "warn",
                            "line": ln,
                            "message": f"location {loc.arg} 配置了 Upgrade 头但未启用 proxy_http_version 1.1",
                            "hint": "WebSocket 代理必须添加 proxy_http_version 1.1;",
                        }
                    )
                m_host = re.match(r"^https?://([^/:;]+)", target)
                if m_host:
                    tname = m_host.group(1)
                    if (
                        tname not in defined_upstreams
                        and not tname.startswith("$")
                        and "." not in tname
                        and tname != "localhost"
                        and not tname.startswith("[")
                    ):
                        issues.append(
                            {
                                "severity": "info",
                                "line": ln,
                                "message": f"proxy_pass 目标 '{tname}' 未在当前片段中定义为 upstream",
                                "hint": "若为容器名或内网 DNS 可忽略；否则请补充 upstream 定义",
                            }
                        )

            routes.append(
                {
                    "server_name": sname_display,
                    "listen": listen_display,
                    "location": loc.arg or "/",
                    "target": loc_target or (f"root {srv_root}" if srv_root else "-"),
                    "tls": is_tls,
                }
            )

        if has_proxy_any and not has_client_max_body:
            issues.append(
                {
                    "severity": "info",
                    "line": srv.start_line,
                    "message": f"反代 server ({sname_display}) 未设置 client_max_body_size",
                    "hint": "Nginx 默认限制请求体 1m，上传大文件建议显式设置（如 20m）",
                }
            )
        if not srv.children and has_tls_redirect:
            routes.append(
                {
                    "server_name": sname_display,
                    "listen": listen_display,
                    "location": "*",
                    "target": "301 -> HTTPS",
                    "tls": False,
                }
            )

    score = _compute_score(issues)
    valid = not any(i["severity"] == "error" for i in issues)
    return {
        "valid": valid,
        "score": score,
        "issues": issues,
        "routes": routes,
        "upstreams": upstreams,
    }


def _compute_score(issues: list[dict[str, Any]]) -> int:
    penalty = 0
    for item in issues:
        sev = item.get("severity")
        if sev == "error":
            penalty += 25
        elif sev == "warn":
            penalty += 8
        else:
            penalty += 2
    return max(0, min(100, 100 - penalty))


# ----------------------------------------------------------------------
# Docker Compose 生成与体检
# ----------------------------------------------------------------------

def generate_compose_config(
    template: str,
    *,
    project_name: str = "app",
    app_port: int = 8000,
    image: str = "python:3.12-slim",
) -> str:
    """根据模板与参数生成符合 Compose v2 规范的配置。"""
    if template not in COMPOSE_TEMPLATES:
        raise ValueError(f"未知的 Compose 模板：{template}")

    proj = re.sub(r"[^a-zA-Z0-9_-]", "-", (project_name or "app").strip()).strip("-") or "app"
    port = int(app_port or 8000)
    img = (image or "python:3.12-slim").strip()
    if ":" not in img.split("/")[-1]:
        img = f"{img}:1.0"

    if template == "web_db_redis":
        return f"""name: {proj}

services:
  web:
    image: {img}
    command: ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "{port}"]
    ports:
      - "{port}:{port}"
    environment:
      DATABASE_URL: "${{DATABASE_URL}}"
      REDIS_URL: "redis://redis:6379/0"
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:{port}/health')"]
      interval: 30s
      timeout: 5s
      retries: 3
    networks:
      - backend

  db:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: "${{POSTGRES_USER:-appuser}}"
      POSTGRES_PASSWORD: "${{POSTGRES_PASSWORD}}"
      POSTGRES_DB: "{proj}"
    volumes:
      - pgdata:/var/lib/postgresql/data
    restart: unless-stopped
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${{POSTGRES_USER:-appuser}} -d {proj}"]
      interval: 10s
      timeout: 5s
      retries: 5
    networks:
      - backend

  redis:
    image: redis:7.2-alpine
    volumes:
      - redisdata:/data
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 10s
      timeout: 3s
      retries: 5
    networks:
      - backend

volumes:
  pgdata:
  redisdata:

networks:
  backend:
    driver: bridge
"""

    if template == "python_app":
        return f"""name: {proj}

services:
  {proj}:
    image: {img}
    working_dir: /app
    command: ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "{port}"]
    ports:
      - "127.0.0.1:{port}:{port}"
    volumes:
      - ./data:/app/data
    environment:
      PYTHONUNBUFFERED: "1"
      APP_ENV: "production"
      API_KEY: "${{API_KEY}}"
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:{port}/health')"]
      interval: 30s
      timeout: 5s
      retries: 3
    networks:
      - appnet

networks:
  appnet:
    driver: bridge
"""

    if template == "nginx_gateway":
        return f"""name: {proj}

services:
  gateway:
    image: nginx:1.27-alpine
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./nginx.conf:/etc/nginx/conf.d/default.conf:ro
    depends_on:
      app:
        condition: service_healthy
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "wget", "-q", "--spider", "http://127.0.0.1/"]
      interval: 30s
      timeout: 5s
      retries: 3
    networks:
      - edge

  app:
    image: {img}
    expose:
      - "{port}"
    environment:
      APP_PORT: "{port}"
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:{port}/health')"]
      interval: 30s
      timeout: 5s
      retries: 3
    networks:
      - edge

networks:
  edge:
    driver: bridge
"""

    # local_llm
    llm_img = img if "llama" in img.lower() or "ollama" in img.lower() or "vllm" in img.lower() else "ghcr.io/ggerganov/llama.cpp:server"
    return f"""name: {proj}

services:
  llm:
    image: {llm_img}
    command: ["-m", "/models/model.gguf", "--host", "0.0.0.0", "--port", "{port}", "-c", "4096"]
    ports:
      - "127.0.0.1:{port}:{port}"
    volumes:
      - ./models:/models:ro
    environment:
      OMP_NUM_THREADS: "8"
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "wget", "-q", "--spider", "http://127.0.0.1:{port}/health"]
      interval: 30s
      timeout: 5s
      retries: 3
    networks:
      - inference

networks:
  inference:
    driver: bridge
"""


def _resolve_env_default(token: str) -> str:
    def _rep(m: re.Match[str]) -> str:
        return m.group(1)

    return _DEFAULT_ENV_RE.sub(_rep, token)


def _expand_port_range(spec: str) -> list[int]:
    spec = spec.strip()
    if not spec:
        return []
    if "-" in spec:
        parts = spec.split("-", 1)
        if parts[0].isdigit() and parts[1].isdigit():
            lo, hi = int(parts[0]), int(parts[1])
            if 1 <= lo <= hi <= 65535 and (hi - lo) <= 512:
                return list(range(lo, hi + 1))
        return []
    if spec.isdigit():
        val = int(spec)
        return [val] if 1 <= val <= 65535 else []
    return []


def _parse_compose_port_bindings(raw_entry: Any) -> tuple[str, list[tuple[str, int, str]]]:
    """解析 Compose ports 条目，返回 (展示文本, [(host_ip, host_port, proto), ...])。"""
    if isinstance(raw_entry, dict):
        proto = str(raw_entry.get("protocol") or "tcp").lower()
        host_ip = str(raw_entry.get("host_ip") or "0.0.0.0").strip()
        pub = raw_entry.get("published")
        tgt = raw_entry.get("target")
        label = f"{host_ip + ':' if host_ip not in ('', '0.0.0.0') else ''}{pub}:{tgt}/{proto}" if pub else f"{tgt}/{proto}"
        if pub is None:
            return label, []
        ports = _expand_port_range(_resolve_env_default(str(pub)))
        return label, [(host_ip, p, proto) for p in ports]

    text = str(raw_entry).strip()
    resolved = _resolve_env_default(text)
    proto = "tcp"
    if "/" in resolved:
        resolved, proto_part = resolved.rsplit("/", 1)
        proto = proto_part.lower() or "tcp"

    # 若含未提供默认值的环境变量，跳过数值冲突展开但保留展示
    if _PURE_ENV_RE.search(resolved):
        return text, []

    host_ip = "0.0.0.0"
    host_spec = ""

    # IPv6 格式 [::1]:8080:80 或 [::1]:8080-8082:80-82
    if resolved.startswith("["):
        m6 = re.match(r"^(\[[^\]]+\]):([^:]+):(.+)$", resolved)
        if m6:
            host_ip = m6.group(1)
            host_spec = m6.group(2)
    else:
        parts = resolved.split(":")
        if len(parts) == 3:
            host_ip, host_spec = parts[0].strip() or "0.0.0.0", parts[1].strip()
        elif len(parts) == 2:
            host_spec = parts[0].strip()
        else:
            # 仅暴露容器端口（随机宿主机端口），不会固定冲突
            return text, []

    ports = _expand_port_range(host_spec)
    return text, [(host_ip, p, proto) for p in ports]


def _host_ips_overlap(ip_a: str, ip_b: str) -> bool:
    wild = {"", "0.0.0.0", "::", "[::]", "*"}
    a = ip_a.strip().lower()
    b = ip_b.strip().lower()
    return a == b or a in wild or b in wild


def _parse_volume_source(entry: Any) -> tuple[str, str]:
    if isinstance(entry, dict):
        src = str(entry.get("source") or "").strip()
        tgt = str(entry.get("target") or "").strip()
        return src, f"{src}:{tgt}" if src else tgt
    text = str(entry).strip()
    parts = text.split(":")
    src = parts[0].strip() if len(parts) >= 2 else ""
    return src, text


def _is_latest_or_untagged(image: str) -> bool:
    img = (image or "").strip()
    if not img or "@" in img:
        return False
    last = img.rsplit("/", 1)[-1]
    if ":" not in last:
        return True
    tag = last.rsplit(":", 1)[-1].lower()
    return tag == "latest"


def audit_compose_config(yaml_text: str) -> dict[str, Any]:
    """离线审计 Docker Compose YAML：端口冲突、安全挂载、凭据泄漏、健康检查与依赖图。"""
    text = yaml_text or ""
    issues: list[dict[str, Any]] = []
    services_out: list[dict[str, Any]] = []

    if not text.strip():
        return {
            "valid": False,
            "score": 0,
            "issues": [{"severity": "error", "service": "(global)", "message": "YAML 内容为空", "hint": "请先粘贴 docker-compose.yml 或从模板生成"}],
            "services": [],
        }

    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as ex:
        mark = getattr(ex, "problem_mark", None)
        loc = f"第 {mark.line + 1} 行" if mark is not None else "语法错误"
        return {
            "valid": False,
            "score": 0,
            "issues": [
                {
                    "severity": "error",
                    "service": "(global)",
                    "message": f"YAML 解析失败（{loc}）：{getattr(ex, 'problem', str(ex))}",
                    "hint": "请检查缩进（使用空格而非 Tab）、冒号后空格与引号配对",
                }
            ],
            "services": [],
        }

    if not isinstance(doc, dict):
        return {
            "valid": False,
            "score": 0,
            "issues": [{"severity": "error", "service": "(global)", "message": "顶层必须是 YAML 映射（字典）对象", "hint": "请确保文件以 services: 等顶层键开头"}],
            "services": [],
        }

    if "version" in doc:
        issues.append(
            {
                "severity": "info",
                "service": "(global)",
                "message": f"检测到已弃用的顶层字段 version: '{doc['version']}'",
                "hint": "Compose v2 已忽略 version 字段，可直接删除",
            }
        )

    services = doc.get("services")
    if not isinstance(services, dict) or not services:
        return {
            "valid": False,
            "score": 10,
            "issues": [
                *issues,
                {"severity": "error", "service": "(global)", "message": "缺少有效的 services 映射", "hint": "请在顶层定义 services: 并至少包含一个服务"},
            ],
            "services": [],
        }

    top_volumes = set(doc.get("volumes").keys()) if isinstance(doc.get("volumes"), dict) else set()
    top_networks = set(doc.get("networks").keys()) if isinstance(doc.get("networks"), dict) else set()

    # 记录已占用的宿主机端口：port -> [(service, host_ip, proto)]
    host_port_claims: dict[tuple[int, str], list[tuple[str, str]]] = {}
    service_names = set(str(k) for k in services.keys())

    for raw_name, cfg in services.items():
        name = str(raw_name)
        if not isinstance(cfg, dict):
            issues.append(
                {
                    "severity": "error",
                    "service": name,
                    "message": f"服务 '{name}' 配置必须是字典映射",
                    "hint": "请检查缩进或是否为空块",
                }
            )
            continue

        image = str(cfg.get("image") or "")
        has_build = "build" in cfg
        if not image and not has_build:
            issues.append(
                {
                    "severity": "error",
                    "service": name,
                    "message": f"服务 '{name}' 既未指定 image 也未指定 build",
                    "hint": "请补充 image 或 build 配置",
                }
            )
        elif image and _is_latest_or_untagged(image):
            issues.append(
                {
                    "severity": "warn",
                    "service": name,
                    "message": f"镜像 '{image}' 未固定版本标签（默认 latest）",
                    "hint": "建议固定具体主/次版本（如 nginx:1.27-alpine）避免不可复现升级",
                }
            )

        if cfg.get("privileged") is True:
            issues.append(
                {
                    "severity": "error",
                    "service": name,
                    "message": "启用了 privileged: true 特权模式",
                    "hint": "请移除 privileged 并改用最小权限 cap_add",
                }
            )

        cap_add = cfg.get("cap_add") or []
        if isinstance(cap_add, list):
            upper_caps = {str(c).upper() for c in cap_add}
            if "ALL" in upper_caps or "SYS_ADMIN" in upper_caps:
                issues.append(
                    {
                        "severity": "warn",
                        "service": name,
                        "message": f"赋予了高危 Linux Capability：{', '.join(sorted(upper_caps & {'ALL', 'SYS_ADMIN'}))}",
                        "hint": "请仅保留业务所需的最小能力集",
                    }
                )

        if str(cfg.get("network_mode") or "").strip().lower() == "host":
            issues.append(
                {
                    "severity": "warn",
                    "service": name,
                    "message": "使用了 network_mode: host（共享宿主机网络命名空间）",
                    "hint": "会弱化端口隔离并可能与宿主机服务冲突，优先使用 bridge 网络",
                }
            )

        restart_val = str(cfg.get("restart") or "").strip()
        if not restart_val:
            issues.append(
                {
                    "severity": "info",
                    "service": name,
                    "message": "未设置 restart 重启策略",
                    "hint": "建议添加 restart: unless-stopped 保障异常退出后自动拉起",
                }
            )

        if "healthcheck" not in cfg:
            issues.append(
                {
                    "severity": "info",
                    "service": name,
                    "message": "未配置 healthcheck 健康检查",
                    "hint": "建议配置 healthcheck 配合 depends_on condition: service_healthy",
                }
            )

        # 端口解析与冲突检测
        ports_display: list[str] = []
        raw_ports = cfg.get("ports") or []
        seen_in_self: set[tuple[str, int, str]] = set()
        if isinstance(raw_ports, list):
            for entry in raw_ports:
                label, bindings = _parse_compose_port_bindings(entry)
                ports_display.append(label)
                for hip, hport, proto in bindings:
                    self_sig = (hip.lower(), hport, proto)
                    if self_sig in seen_in_self:
                        issues.append(
                            {
                                "severity": "error",
                                "service": name,
                                "message": f"同一服务内重复绑定宿主机端口 {hip}:{hport}/{proto}",
                                "hint": "请移除重复的 ports 映射项",
                            }
                        )
                    seen_in_self.add(self_sig)

                    key = (hport, proto)
                    prev_claims = host_port_claims.setdefault(key, [])
                    for prev_svc, prev_ip in prev_claims:
                        if prev_svc == name:
                            continue
                        if _host_ips_overlap(prev_ip, hip):
                            issues.append(
                                {
                                    "severity": "error",
                                    "service": name,
                                    "message": f"宿主机端口冲突：{hport}/{proto} 同时被 '{prev_svc}' ({prev_ip}) 与 '{name}' ({hip}) 占用",
                                    "hint": "请为其中一个服务更换宿主机映射端口或绑定到不同的 host_ip",
                                }
                            )
                    prev_claims.append((name, hip))

        # 卷挂载安全检查 & 命名卷声明检查
        volumes_display: list[str] = []
        raw_vols = cfg.get("volumes") or []
        if isinstance(raw_vols, list):
            for v in raw_vols:
                src, disp = _parse_volume_source(v)
                volumes_display.append(disp)
                if not src:
                    continue
                if src in _DANGEROUS_MOUNTS:
                    sev, msg = _DANGEROUS_MOUNTS[src]
                    issues.append(
                        {
                            "severity": sev,
                            "service": name,
                            "message": msg,
                            "hint": f"请评估是否必须挂载 {src}，如确需读取请添加 :ro 只读标志",
                        }
                    )
                elif not src.startswith(("/", ".", "~", "$")) and top_volumes is not None and src not in top_volumes:
                    issues.append(
                        {
                            "severity": "warn",
                            "service": name,
                            "message": f"引用了未在顶层 volumes: 中声明的命名卷 '{src}'",
                            "hint": f"请在文件末尾补充 volumes:\\n  {src}:",
                        }
                    )

        # environment 硬编码敏感信息扫描
        env_raw = cfg.get("environment")
        env_pairs: list[tuple[str, str]] = []
        if isinstance(env_raw, dict):
            env_pairs = [(str(k), "" if v is None else str(v)) for k, v in env_raw.items()]
        elif isinstance(env_raw, list):
            for item in env_raw:
                s = str(item)
                if "=" in s:
                    ek, ev = s.split("=", 1)
                    env_pairs.append((ek.strip(), ev.strip()))
        for ek, ev in env_pairs:
            if not ev or not _SECRET_KEY_RE.search(ek):
                continue
            if _PURE_ENV_RE.search(ev):
                continue
            if any(ph in ev.lower() for ph in _NGINX_PLACEHOLDER_SECRET):
                continue
            issues.append(
                {
                    "severity": "warn",
                    "service": name,
                    "message": f"环境变量 '{ek}' 疑似存在硬编码明文凭证",
                    "hint": f"建议改为 ${{{ek}}} 并通过 .env 文件或 Docker Secret 注入",
                }
            )

        # depends_on 完整性
        deps_raw = cfg.get("depends_on")
        deps_list: list[str] = []
        if isinstance(deps_raw, list):
            deps_list = [str(d) for d in deps_raw]
        elif isinstance(deps_raw, dict):
            deps_list = [str(d) for d in deps_raw.keys()]
        for dep in deps_list:
            if dep not in service_names:
                issues.append(
                    {
                        "severity": "error",
                        "service": name,
                        "message": f"depends_on 引用了不存在的服务 '{dep}'",
                        "hint": "请检查服务名拼写或补齐对应服务定义",
                    }
                )

        # networks 声明检查
        nets_raw = cfg.get("networks")
        nets_list: list[str] = []
        if isinstance(nets_raw, list):
            nets_list = [str(n) for n in nets_raw]
        elif isinstance(nets_raw, dict):
            nets_list = [str(n) for n in nets_raw.keys()]
        for net in nets_list:
            if net != "default" and net not in top_networks:
                issues.append(
                    {
                        "severity": "warn",
                        "service": name,
                        "message": f"引用了未在顶层 networks: 中声明的网络 '{net}'",
                        "hint": f"请在文件末尾补充 networks:\\n  {net}:",
                    }
                )

        services_out.append(
            {
                "name": name,
                "image": image or "(build)",
                "ports": ports_display,
                "volumes": volumes_display,
                "depends_on": deps_list,
                "networks": nets_list,
                "restart": restart_val or "-",
            }
        )

    score = _compute_score(issues)
    valid = not any(i["severity"] == "error" for i in issues)
    return {
        "valid": valid,
        "score": score,
        "issues": issues,
        "services": services_out,
    }
