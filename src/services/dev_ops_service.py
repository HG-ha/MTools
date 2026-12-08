# -*- coding: utf-8 -*-
"""零依赖 DevOps 与代码分析服务：Docker 转换、配置生成、ID 反解、Unicode 检查、日志分析、Web/CSS 工具。"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import time
import unicodedata
import uuid
from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
import threading
from typing import Any, Callable, Optional

import yaml


class DevOpsService:
    """无新增依赖的 DevOps、ID、Unicode、日志与 Web/CSS 服务。"""

    # ==================== 1. Docker Run <-> Docker Compose 互转 ====================

    @classmethod
    def docker_run_to_compose(cls, command: str) -> str:
        """将 `docker run ...` 命令转换为标准 `docker-compose.yml`。"""
        raw = (command or "").strip()
        # 处理行尾续行符 \
        raw = re.sub(r"\\\s*\n", " ", raw)
        tokens = shlex.split(raw)
        if not tokens:
            raise ValueError("Docker 命令不能为空")
        if tokens[0] == "docker":
            tokens = tokens[1:]
        if tokens and tokens[0] == "run":
            tokens = tokens[1:]

        service: dict[str, Any] = {}
        ports: list[str] = []
        volumes: list[str] = []
        env: list[str] = []
        env_files: list[str] = []
        networks: list[str] = []
        labels: list[str] = []
        name = ""
        image = ""
        cmd_args: list[str] = []

        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if image:
                cmd_args.append(tok)
                i += 1
                continue

            if tok in ("-d", "--detach", "--rm"):
                i += 1
                continue
            if tok in ("-i", "-t", "-it", "-ti", "--interactive", "--tty"):
                if "i" in tok or tok == "--interactive":
                    service["stdin_open"] = True
                if "t" in tok or tok == "--tty":
                    service["tty"] = True
                i += 1
                continue
            if tok == "--privileged":
                service["privileged"] = True
                i += 1
                continue

            def _next_val() -> str:
                nonlocal i
                if "=" in tok:
                    return tok.split("=", 1)[1]
                if i + 1 >= len(tokens):
                    raise ValueError(f"参数 {tok} 缺少值")
                i += 1
                return tokens[i]

            key = tok.split("=", 1)[0]
            if key in ("-p", "--publish"):
                ports.append(_next_val())
            elif key in ("-v", "--volume"):
                volumes.append(_next_val())
            elif key in ("-e", "--env"):
                env.append(_next_val())
            elif key == "--env-file":
                env_files.append(_next_val())
            elif key == "--name":
                name = _next_val()
            elif key == "--restart":
                service["restart"] = _next_val()
            elif key in ("--network", "--net"):
                networks.append(_next_val())
            elif key in ("-w", "--workdir"):
                service["working_dir"] = _next_val()
            elif key in ("-u", "--user"):
                service["user"] = _next_val()
            elif key in ("-h", "--hostname"):
                service["hostname"] = _next_val()
            elif key in ("-l", "--label"):
                labels.append(_next_val())
            elif key == "--entrypoint":
                service["entrypoint"] = _next_val()
            elif key in ("-m", "--memory"):
                service.setdefault("deploy", {}).setdefault("resources", {}).setdefault("limits", {})["memory"] = _next_val()
            elif key == "--cpus":
                service.setdefault("deploy", {}).setdefault("resources", {}).setdefault("limits", {})["cpus"] = _next_val()
            elif tok.startswith("-"):
                # 跳过未知标志及其可能的值
                if "=" not in tok and i + 1 < len(tokens) and not tokens[i + 1].startswith("-"):
                    i += 1
            else:
                image = tok
            i += 1

        if not image:
            raise ValueError("未在 docker run 命令中识别到镜像名称")

        svc_name = re.sub(r"[^a-zA-Z0-9_-]", "_", name or image.split("/")[-1].split(":")[0]) or "app"
        ordered: dict[str, Any] = {"image": image}
        if name:
            ordered["container_name"] = name
        ordered.update(service)
        if ports:
            ordered["ports"] = ports
        if volumes:
            ordered["volumes"] = volumes
        if env:
            ordered["environment"] = env
        if env_files:
            ordered["env_file"] = env_files
        if labels:
            ordered["labels"] = labels
        if networks:
            ordered["networks"] = networks
        if cmd_args:
            ordered["command"] = " ".join(cmd_args) if len(cmd_args) == 1 else cmd_args

        doc: dict[str, Any] = {"services": {svc_name: ordered}}
        if networks:
            doc["networks"] = {n: {"external": True} for n in networks}
        return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)

    @classmethod
    def compose_to_docker_run(cls, yaml_text: str) -> str:
        """将 `docker-compose.yml` 转换为等价的 `docker run` 命令列表。"""
        data = yaml.safe_load(yaml_text) or {}
        services = data.get("services")
        if not isinstance(services, dict) or not services:
            raise ValueError("未找到有效的 services 定义")

        commands: list[str] = []
        for svc_name, cfg in services.items():
            if not isinstance(cfg, dict) or not cfg.get("image"):
                continue
            parts = ["docker run -d"]
            cname = cfg.get("container_name") or svc_name
            parts.append(f"--name {shlex.quote(str(cname))}")
            if cfg.get("restart"):
                parts.append(f"--restart {shlex.quote(str(cfg['restart']))}")
            if cfg.get("privileged"):
                parts.append("--privileged")
            if cfg.get("working_dir"):
                parts.append(f"-w {shlex.quote(str(cfg['working_dir']))}")
            if cfg.get("user"):
                parts.append(f"-u {shlex.quote(str(cfg['user']))}")
            if cfg.get("hostname"):
                parts.append(f"-h {shlex.quote(str(cfg['hostname']))}")
            for p in cfg.get("ports") or []:
                if isinstance(p, dict):
                    pub = p.get("published")
                    tgt = p.get("target")
                    hip = p.get("host_ip")
                    proto = p.get("protocol")
                    spec = f"{pub}:{tgt}" if pub is not None and tgt is not None else str(tgt or pub or "")
                    if hip:
                        spec = f"{hip}:{spec}"
                    if proto and str(proto).lower() != "tcp":
                        spec = f"{spec}/{proto}"
                    if spec:
                        parts.append(f"-p {shlex.quote(spec)}")
                else:
                    parts.append(f"-p {shlex.quote(str(p))}")
            for v in cfg.get("volumes") or []:
                if isinstance(v, dict):
                    src_v = v.get("source", "")
                    tgt_v = v.get("target", "")
                    ro = ":ro" if v.get("read_only") else ""
                    spec = f"{src_v}:{tgt_v}{ro}" if src_v and tgt_v else str(tgt_v or src_v)
                    if spec:
                        parts.append(f"-v {shlex.quote(spec)}")
                else:
                    parts.append(f"-v {shlex.quote(str(v))}")
            env = cfg.get("environment")
            if isinstance(env, dict):
                for k, v in env.items():
                    parts.append(f"-e {shlex.quote(f'{k}={v}')}")
            elif isinstance(env, list):
                for item in env:
                    parts.append(f"-e {shlex.quote(str(item))}")
            for n in (cfg.get("networks") or []):
                parts.append(f"--network {shlex.quote(str(n))}")
            parts.append(shlex.quote(str(cfg["image"])))
            cmd = cfg.get("command")
            if isinstance(cmd, list):
                parts.extend(shlex.quote(str(c)) for c in cmd)
            elif isinstance(cmd, str) and cmd.strip():
                parts.append(cmd.strip())
            commands.append(" \\\n  ".join(parts))
        return "\n\n".join(commands)

    # ==================== 2. Nginx / .gitignore / .editorconfig / LICENSE 生成 ====================

    @classmethod
    def generate_nginx_config(
        cls,
        domain: str = "example.com",
        upstream: str = "http://127.0.0.1:8000",
        port: int = 80,
        enable_ssl: bool = False,
        enable_gzip: bool = True,
        enable_cors: bool = False,
        enable_ws: bool = False,
        spa_fallback: bool = False,
    ) -> str:
        """按选项生成实用 Nginx server 配置块。"""
        dom = (domain or "example.com").strip()
        up = (upstream or "http://127.0.0.1:8000").strip()
        lines: list[str] = ["server {"]
        if enable_ssl:
            lines.extend([
                "    listen 443 ssl http2;",
                f"    server_name {dom};",
                f"    ssl_certificate     /etc/letsencrypt/live/{dom}/fullchain.pem;",
                f"    ssl_certificate_key /etc/letsencrypt/live/{dom}/privkey.pem;",
                "    ssl_protocols       TLSv1.2 TLSv1.3;",
            ])
        else:
            lines.extend([
                f"    listen {int(port)};",
                f"    server_name {dom};",
            ])

        if enable_gzip:
            lines.extend([
                "",
                "    gzip on;",
                "    gzip_min_length 1024;",
                "    gzip_types text/plain text/css application/json application/javascript application/xml image/svg+xml;",
            ])

        lines.append("")
        if spa_fallback:
            lines.extend([
                "    root /var/www/html;",
                "    index index.html;",
                "",
                "    location / {",
                "        try_files $uri $uri/ /index.html;",
                "    }",
                "",
                "    location /api/ {",
                f"        proxy_pass {up};",
            ])
        else:
            lines.extend([
                "    location / {",
                f"        proxy_pass {up};",
            ])

        lines.extend([
            "        proxy_set_header Host $host;",
            "        proxy_set_header X-Real-IP $remote_addr;",
            "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
            "        proxy_set_header X-Forwarded-Proto $scheme;",
        ])
        if enable_ws:
            lines.extend([
                "        proxy_http_version 1.1;",
                "        proxy_set_header Upgrade $http_upgrade;",
                '        proxy_set_header Connection "upgrade";',
            ])
        if enable_cors:
            lines.extend([
                "        add_header Access-Control-Allow-Origin * always;",
                "        add_header Access-Control-Allow-Methods 'GET, POST, PUT, DELETE, OPTIONS' always;",
                "        add_header Access-Control-Allow-Headers 'Authorization, Content-Type' always;",
            ])
        lines.extend(["    }", "}"])
        return "\n".join(lines)

    _GITIGNORE_TEMPLATES: dict[str, list[str]] = {
        "python": ["__pycache__/", "*.py[cod]", ".venv/", "venv/", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/", "dist/", "build/", "*.egg-info/"],
        "node": ["node_modules/", "dist/", "build/", ".next/", ".nuxt/", "npm-debug.log*", "yarn-error.log*", ".pnpm-store/", ".env.local"],
        "go": ["bin/", "*.exe", "*.test", "*.out", "vendor/", "coverage.out"],
        "rust": ["target/", "Cargo.lock", "**/*.rs.bk"],
        "java": ["target/", "*.class", "*.jar", "*.war", ".gradle/", "build/", "out/"],
        "macos": [".DS_Store", ".AppleDouble", "._*", ".Spotlight-V100", ".Trashes"],
        "windows": ["Thumbs.db", "ehthumbs.db", "Desktop.ini", "*.lnk"],
        "ide": [".idea/", ".vscode/*", "!.vscode/extensions.json", "*.swp", "*.swo", "*.iml"],
        "docker": [".dockerignore", "docker-compose.override.yml"],
    }

    @classmethod
    def generate_gitignore(cls, stacks: list[str]) -> str:
        """按技术栈列表组合生成 .gitignore 文件内容。"""
        selected = [s.strip().lower() for s in stacks if s.strip()]
        if not selected:
            selected = ["python", "node", "macos", "windows", "ide"]
        sections: list[str] = []
        for s in selected:
            rules = cls._GITIGNORE_TEMPLATES.get(s)
            if rules:
                sections.append(f"# === {s.upper()} ===\n" + "\n".join(rules))
        return "\n\n".join(sections)

    @classmethod
    def generate_editorconfig(cls, indent_style: str = "space", indent_size: int = 4) -> str:
        return (
            "root = true\n\n"
            "[*]\n"
            "charset = utf-8\n"
            "end_of_line = lf\n"
            f"indent_style = {indent_style}\n"
            f"indent_size = {int(indent_size)}\n"
            "insert_final_newline = true\n"
            "trim_trailing_whitespace = true\n\n"
            "[*.{js,ts,tsx,jsx,json,yml,yaml,css,html}]\n"
            "indent_size = 2\n\n"
            "[Makefile]\n"
            "indent_style = tab\n"
        )

    @classmethod
    def generate_license(cls, license_type: str = "MIT", author: str = "MTools Developer", year: int = 2026) -> str:
        lt = (license_type or "MIT").strip().upper()
        if lt == "APACHE-2.0":
            return (
                f"Copyright {year} {author}\n\n"
                'Licensed under the Apache License, Version 2.0 (the "License");\n'
                "you may not use this file except in compliance with the License.\n"
                "You may obtain a copy of the License at\n\n"
                "    http://www.apache.org/licenses/LICENSE-2.0\n"
            )
        return (
            f"MIT License\n\nCopyright (c) {year} {author}\n\n"
            "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
            'of this software and associated documentation files (the "Software"), to deal\n'
            "in the Software without restriction, including without limitation the rights\n"
            "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell\n"
            "copies of the Software, and to permit persons to whom the Software is\n"
            "furnished to do so, subject to the following conditions:\n\n"
            'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.\n'
        )

    # ==================== 3. UUID v7 / ULID / Snowflake / ObjectId 生成与反解 ====================

    _CROCKFORD32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    _NANOID_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqrstuvwxyz-"
    _TWITTER_EPOCH_MS = 1288834974657

    @classmethod
    def _gen_uuid7(cls) -> str:
        ms = int(time.time() * 1000) & ((1 << 48) - 1)
        rand_a = secrets.randbits(12)
        rand_b = secrets.randbits(62)
        val = (ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
        return str(uuid.UUID(int=val))

    @classmethod
    def _gen_ulid(cls) -> str:
        ms = int(time.time() * 1000) & ((1 << 48) - 1)
        rand80 = secrets.randbits(80)
        val = (ms << 80) | rand80
        chars = []
        for _ in range(26):
            chars.append(cls._CROCKFORD32[val & 31])
            val >>= 5
        return "".join(reversed(chars))

    @classmethod
    def _gen_snowflake(cls, datacenter_id: int = 1, worker_id: int = 1, seq: int = 0, epoch_ms: int = _TWITTER_EPOCH_MS) -> str:
        ms = max(0, int(time.time() * 1000) - epoch_ms)
        dc = int(datacenter_id) & 0x1F
        wk = int(worker_id) & 0x1F
        sq = int(seq) & 0xFFF
        sid = (ms << 22) | (dc << 17) | (wk << 12) | sq
        return str(sid)

    @classmethod
    def _gen_objectid(cls, seq: int = 0) -> str:
        ts = int(time.time()) & 0xFFFFFFFF
        rand5 = secrets.token_bytes(5)
        cnt = ((os.getpid() + seq) & 0xFFFFFF).to_bytes(3, "big")
        return (ts.to_bytes(4, "big") + rand5 + cnt).hex()

    @classmethod
    def generate_ids(cls, kind: str = "uuid7", count: int = 5, datacenter_id: int = 1, worker_id: int = 1) -> list[str]:
        """批量生成 UUID v1/v4/v7、ULID、Snowflake、MongoDB ObjectId 或 NanoID。"""
        k = (kind or "uuid7").strip().lower()
        n = max(1, min(int(count), 100))
        out: list[str] = []
        for idx in range(n):
            if k == "uuid1":
                out.append(str(uuid.uuid1()))
            elif k == "uuid4":
                out.append(str(uuid.uuid4()))
            elif k == "uuid7":
                out.append(cls._gen_uuid7())
            elif k == "ulid":
                out.append(cls._gen_ulid())
            elif k == "snowflake":
                out.append(cls._gen_snowflake(datacenter_id, worker_id, idx))
            elif k == "objectid":
                out.append(cls._gen_objectid(idx))
            elif k == "nanoid":
                out.append("".join(secrets.choice(cls._NANOID_ALPHABET) for _ in range(21)))
            else:
                raise ValueError(f"不支持的 ID 类型: {kind}")
        return out

    _BASE62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    _KSUID_EPOCH_S = 1400000000

    @classmethod
    def _format_ts(cls, ts_seconds: float) -> dict[str, str]:
        dt_utc = datetime.fromtimestamp(ts_seconds, tz=timezone.utc)
        dt_local = dt_utc.astimezone()
        return {
            "datetime_utc": dt_utc.isoformat(),
            "datetime_local": dt_local.strftime("%Y-%m-%d %H:%M:%S %z"),
        }

    @classmethod
    def inspect_id(cls, raw_id: str, snowflake_epoch_ms: int = _TWITTER_EPOCH_MS) -> dict[str, Any]:
        """自动识别并反解 UUID(v1-v7)、ULID、KSUID、MongoDB ObjectId、Snowflake 或 NanoID。"""
        s = (raw_id or "").strip()
        if not s:
            raise ValueError("待解析 ID 不能为空")

        # 1. UUID（兼容标准带连字符、32 位无连字符、urn:uuid:...、{...}）
        try:
            u = uuid.UUID(s)
            ver = u.version
            info: dict[str, Any] = {
                "type": f"UUID v{ver}" if ver is not None else "UUID (Nil/Max)",
                "canonical": str(u),
                "version": ver,
                "variant": u.variant,
                "hex": u.hex,
                "has_timestamp": ver in (1, 6, 7),
            }
            if ver == 7:
                ms = u.int >> 80
                info["timestamp_ms"] = ms
                info.update(cls._format_ts(ms / 1000.0))
            elif ver == 6:
                # RFC 9562 UUIDv6: top 60 bits are reordered Gregorian 100-ns timestamp
                t_high = (u.int >> 80) & 0xFFFFFFFFFFFF
                t_low = (u.int >> 64) & 0x0FFF
                t60 = (t_high << 12) | t_low
                unix_s = (t60 - 0x01B21DD213814000) / 1e7
                info["timestamp_ms"] = int(unix_s * 1000)
                info.update(cls._format_ts(unix_s))
            elif ver == 1:
                unix_s = (u.time - 0x01B21DD213814000) / 1e7
                info["timestamp_ms"] = int(unix_s * 1000)
                info.update(cls._format_ts(unix_s))
                info["node_hex"] = f"{u.node:012x}"
                info["clock_seq"] = u.clock_seq
            elif ver == 4:
                info["note"] = "UUID v4 为纯随机 122-bit ID，不含时间戳"
            return info
        except ValueError:
            pass

        # 2. ULID (26 chars Crockford Base32, first char must be 0-7 to fit 128 bits)
        if len(s) == 26 and s[0] in "01234567" and all(c.upper() in cls._CROCKFORD32 for c in s):
            val = 0
            for ch in s.upper():
                val = (val << 5) | cls._CROCKFORD32.index(ch)
            ms = val >> 80
            rand_hex = f"{val & ((1 << 80) - 1):020x}"
            return {
                "type": "ULID",
                "canonical": s.upper(),
                "has_timestamp": True,
                "timestamp_ms": ms,
                **cls._format_ts(ms / 1000.0),
                "randomness_hex": rand_hex,
            }

        # 3. KSUID (27 chars Base62 -> 160-bit: 32-bit ts since 1400000000 + 128-bit payload)
        if len(s) == 27 and all(c in cls._BASE62 for c in s):
            val = 0
            for ch in s:
                val = val * 62 + cls._BASE62.index(ch)
            if val < (1 << 160):
                ts = (val >> 128) + cls._KSUID_EPOCH_S
                payload_hex = f"{val & ((1 << 128) - 1):032x}"
                return {
                    "type": "KSUID",
                    "canonical": s,
                    "has_timestamp": True,
                    "timestamp_s": ts,
                    **cls._format_ts(float(ts)),
                    "payload_hex": payload_hex,
                }

        # 4. MongoDB ObjectId (24 hex chars)
        if re.fullmatch(r"[0-9a-fA-F]{24}", s):
            ts = int(s[:8], 16)
            return {
                "type": "MongoDB ObjectId",
                "canonical": s.lower(),
                "has_timestamp": True,
                "timestamp_s": ts,
                **cls._format_ts(float(ts)),
                "random_node_hex": s[8:18].lower(),
                "counter": int(s[18:24], 16),
            }

        # 5. Snowflake 64-bit integer
        if re.fullmatch(r"\d{15,20}", s):
            val = int(s)
            if val < (1 << 64):
                ms = (val >> 22) + int(snowflake_epoch_ms)
                dc = (val >> 17) & 0x1F
                wk = (val >> 12) & 0x1F
                seq = val & 0xFFF
                res: dict[str, Any] = {
                    "type": "Snowflake (64-bit)",
                    "canonical": s,
                    "has_timestamp": True,
                    "epoch_ms": int(snowflake_epoch_ms),
                    "timestamp_ms": ms,
                    "datacenter_id": dc,
                    "worker_id": wk,
                    "sequence": seq,
                }
                try:
                    res.update(cls._format_ts(ms / 1000.0))
                except (OverflowError, OSError, ValueError):
                    res["datetime_utc"] = "超出有效时间范围（请检查 Epoch 设置）"
                return res

        # 6. NanoID（默认 21 位 URL 安全字符集 A-Za-z0-9_-，同时兼容自定义长度 8~64 位）
        if re.fullmatch(r"[0-9A-Za-z_-]{8,64}", s):
            import math
            is_standard = len(s) == 21
            entropy_bits = round(len(s) * math.log2(64), 2)
            return {
                "type": "NanoID" if is_standard else f"NanoID / 随机字符串 ({len(s)} 位)",
                "canonical": s,
                "length": len(s),
                "alphabet": "URL-safe (A-Za-z0-9_-, 64 chars)",
                "entropy_bits": entropy_bits,
                "has_timestamp": False,
                "note": "NanoID 为纯随机 URL 安全 ID，不包含嵌入式时间戳或节点信息",
            }

        raise ValueError("未能识别该 ID 格式（支持 UUID v1-v7、ULID、KSUID、ObjectId、Snowflake、NanoID）")

    # ==================== 4. Unicode 与隐形字符检测清理 ====================

    _INVISIBLE_CODEPOINTS = {
        0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C,
        0x202D, 0x202E, 0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xFEFF, 0x00AD,
    }

    @classmethod
    def inspect_unicode(cls, text: str, max_chars: int = 300) -> dict[str, Any]:
        """逐字符解析 Unicode 码点、名称、UTF-8/UTF-16 字节与隐形字符统计。"""
        chars_info: list[dict[str, Any]] = []
        invisible_count = 0
        for idx, ch in enumerate(text):
            cp = ord(ch)
            cat = unicodedata.category(ch)
            is_inv = cp in cls._INVISIBLE_CODEPOINTS or (cat in ("Cf", "Cc") and ch not in ("\n", "\r", "\t"))
            if is_inv:
                invisible_count += 1
            if idx < max_chars:
                chars_info.append({
                    "index": idx,
                    "char": repr(ch) if is_inv else ch,
                    "codepoint": f"U+{cp:04X}",
                    "name": unicodedata.name(ch, "<UNNAMED>"),
                    "category": cat,
                    "utf8_hex": ch.encode("utf-8").hex(" ").upper(),
                    "utf16_be_hex": ch.encode("utf-16-be").hex(" ").upper(),
                    "invisible": is_inv,
                })
        return {
            "length": len(text),
            "utf8_bytes": len(text.encode("utf-8")),
            "invisible_count": invisible_count,
            "chars": chars_info,
        }

    @classmethod
    def clean_invisible_chars(cls, text: str, normalize_width: bool = False) -> dict[str, Any]:
        """移除零宽字符/BOM/控制符，可选执行 NFKC 全角转半角规范化。"""
        removed = 0
        out_chars: list[str] = []
        for ch in text:
            cp = ord(ch)
            cat = unicodedata.category(ch)
            if cp in cls._INVISIBLE_CODEPOINTS or (cat in ("Cf", "Cc") and ch not in ("\n", "\r", "\t")):
                removed += 1
                continue
            out_chars.append(ch)
        cleaned = "".join(out_chars)
        if normalize_width:
            cleaned = unicodedata.normalize("NFKC", cleaned)
        return {"cleaned": cleaned, "removed_count": removed}

    # ==================== 5. 日志分析与 JSONL 表格提取（支持数百 MB ~ GB 级流式扫描） ====================

    _LEVEL_RE = re.compile(r"\b(FATAL|CRITICAL|ERROR|ERR|WARN|WARNING|INFO|DEBUG|TRACE)\b", re.IGNORECASE)
    _TS_NORM_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?")
    _JSON_FAST_LVL_RE = re.compile(
        r'"(?:level|lvl|severity)"\s*:\s*"(FATAL|CRITICAL|ERROR|ERR|WARN|WARNING|INFO|DEBUG|TRACE)"',
        re.IGNORECASE,
    )
    MAX_UNIQUE_ERR_BUCKETS = 4096

    @classmethod
    def _classify_log_line(
        cls,
        ln: str,
        jsonl_rows: list[dict[str, Any]],
        *,
        parse_json_sample: bool,
    ) -> str:
        stripped = ln.strip()
        detected_lvl = "OTHER"
        if stripped.startswith("{") and stripped.endswith("}"):
            if parse_json_sample:
                try:
                    obj = json.loads(stripped)
                    if isinstance(obj, dict):
                        jsonl_rows.append(obj)
                        raw_l = str(obj.get("level") or obj.get("lvl") or obj.get("severity") or "").upper()
                        if raw_l:
                            return "ERROR" if raw_l in ("ERR", "FATAL", "CRITICAL") else ("WARN" if raw_l == "WARNING" else raw_l)
                except Exception:
                    pass
            else:
                jm = cls._JSON_FAST_LVL_RE.search(stripped)
                if jm:
                    raw_l = jm.group(1).upper()
                    return "ERROR" if raw_l in ("ERR", "FATAL", "CRITICAL") else ("WARN" if raw_l == "WARNING" else raw_l)

        m = cls._LEVEL_RE.search(ln)
        if m:
            raw_l = m.group(1).upper()
            if raw_l in ("ERR", "FATAL", "CRITICAL"):
                detected_lvl = "ERROR"
            elif raw_l == "WARNING":
                detected_lvl = "WARN"
            else:
                detected_lvl = raw_l
        return detected_lvl

    @classmethod
    def analyze_logs(
        cls,
        text: str,
        keyword: str = "",
        use_regex: bool = False,
        level_filter: str = "ALL",
        max_matched_lines: int = 2000,
    ) -> dict[str, Any]:
        """统计日志级别分布、按正则/关键字过滤，并自动提取 JSONL 字段与高频错误。"""
        lines = (text or "").splitlines()
        level_counts: Counter[str] = Counter()
        filtered: list[str] = []
        matched_total = 0
        error_messages: Counter[str] = Counter()
        jsonl_rows: list[dict[str, Any]] = []

        regex = re.compile(keyword, re.IGNORECASE) if (keyword and use_regex) else None
        kw_low = keyword.lower()
        lvl_target = (level_filter or "ALL").strip().upper()

        for ln in lines:
            if not ln.strip():
                continue
            detected_lvl = cls._classify_log_line(ln, jsonl_rows, parse_json_sample=(len(jsonl_rows) < 60))
            level_counts[detected_lvl] += 1
            if detected_lvl == "ERROR":
                norm = cls._TS_NORM_RE.sub("<TS>", ln.strip())[:140]
                if norm in error_messages or len(error_messages) < cls.MAX_UNIQUE_ERR_BUCKETS:
                    error_messages[norm] += 1

            if lvl_target != "ALL" and detected_lvl != lvl_target:
                continue
            if keyword:
                if regex:
                    if not regex.search(ln):
                        continue
                elif kw_low not in ln.lower():
                    continue
            matched_total += 1
            if len(filtered) < max_matched_lines:
                filtered.append(ln)

        jsonl_columns = list(dict.fromkeys(k for r in jsonl_rows[:50] for k in r.keys())) if jsonl_rows else []
        return {
            "total_lines": len(lines),
            "matched_count": matched_total,
            "levels": dict(level_counts),
            "top_errors": [{"message": m, "count": c} for m, c in error_messages.most_common(10)],
            "is_jsonl": bool(jsonl_rows),
            "jsonl_columns": jsonl_columns,
            "jsonl_preview": jsonl_rows[:30],
            "matched_lines": filtered,
            "truncated_matches": matched_total > len(filtered),
        }

    @staticmethod
    def read_file_head_tail_preview(
        file_path: Path,
        *,
        head_bytes: int = 24576,
        tail_bytes: int = 24576,
    ) -> dict[str, Any]:
        """O(1) 毫秒级读取超大日志文件的首尾片段用于原文预览框，绝不将数百 MB 文件一次性读入 UI。"""
        p = Path(file_path).expanduser().resolve()
        size = p.stat().st_size
        with p.open("rb") as f:
            if size <= head_bytes + tail_bytes:
                raw = f.read()
                return {
                    "file_size": size,
                    "is_partial": False,
                    "preview_text": raw.decode("utf-8", errors="replace"),
                }
            head_raw = f.read(head_bytes)
            f.seek(max(0, size - tail_bytes))
            tail_raw = f.read(tail_bytes)

        head_txt = head_raw.decode("utf-8", errors="replace")
        # 对齐到完整换行，避免中间截断半行乱码
        last_nl = head_txt.rfind("\n")
        if last_nl > 0:
            head_txt = head_txt[:last_nl]
        tail_txt = tail_raw.decode("utf-8", errors="replace")
        first_nl = tail_txt.find("\n")
        if first_nl >= 0:
            tail_txt = tail_txt[first_nl + 1 :]

        omitted_mb = max(0.0, (size - len(head_raw) - len(tail_raw)) / (1024.0 * 1024.0))
        banner = (
            f"\n\n... [大文件流式引擎已启用：中间省略约 {omitted_mb:.2f} MB 原文展示，"
            f"右侧统计与筛选将流式扫描全量 100% 文件内容] ...\n\n"
        )
        return {
            "file_size": size,
            "is_partial": True,
            "preview_text": head_txt + banner + tail_txt,
        }

    @classmethod
    def analyze_log_file_streaming(
        cls,
        file_path: Path,
        *,
        keyword: str = "",
        use_regex: bool = False,
        level_filter: str = "ALL",
        max_matched_lines: int = 2000,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> dict[str, Any]:
        """以 1MB 缓冲逐行流式扫描数百 MB ~ GB 级日志文件，内存占用恒定 < 16MB 且支持随时取消。"""
        p = Path(file_path).expanduser().resolve()
        total_bytes = p.stat().st_size
        level_counts: Counter[str] = Counter()
        filtered: list[str] = []
        matched_total = 0
        total_lines = 0
        error_messages: Counter[str] = Counter()
        jsonl_rows: list[dict[str, Any]] = []
        is_jsonl_detected = False

        regex = re.compile(keyword, re.IGNORECASE) if (keyword and use_regex) else None
        kw_low = keyword.lower()
        lvl_target = (level_filter or "ALL").strip().upper()

        bytes_read = 0
        next_report = 8 * 1024 * 1024  # 每 8MB 回调一次进度，零高频锁竞争
        t0 = time.perf_counter()

        with p.open("rb", buffering=1024 * 1024) as bf:
            for raw_line in bf:
                if cancel_event is not None and (total_lines & 0x1FFF) == 0 and cancel_event.is_set():
                    return {"cancelled": True}
                bytes_read += len(raw_line)
                total_lines += 1
                if progress_cb is not None and bytes_read >= next_report:
                    next_report = bytes_read + 8 * 1024 * 1024
                    try:
                        progress_cb(bytes_read, total_bytes)
                    except Exception:
                        pass

                ln = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not ln or ln.isspace():
                    continue

                want_json_sample = len(jsonl_rows) < 60
                detected_lvl = cls._classify_log_line(ln, jsonl_rows, parse_json_sample=want_json_sample)
                if jsonl_rows:
                    is_jsonl_detected = True

                level_counts[detected_lvl] += 1
                if detected_lvl == "ERROR":
                    norm = cls._TS_NORM_RE.sub("<TS>", ln.strip())[:140]
                    if norm in error_messages or len(error_messages) < cls.MAX_UNIQUE_ERR_BUCKETS:
                        error_messages[norm] += 1

                if lvl_target != "ALL" and detected_lvl != lvl_target:
                    continue
                if keyword:
                    if regex:
                        if not regex.search(ln):
                            continue
                    elif kw_low not in ln.lower():
                        continue

                matched_total += 1
                if len(filtered) < max_matched_lines:
                    filtered.append(f"[{total_lines}] {ln}")

        if progress_cb is not None:
            try:
                progress_cb(total_bytes, total_bytes)
            except Exception:
                pass

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        jsonl_columns = list(dict.fromkeys(k for r in jsonl_rows[:50] for k in r.keys())) if jsonl_rows else []
        return {
            "cancelled": False,
            "file_size": total_bytes,
            "elapsed_ms": elapsed_ms,
            "total_lines": total_lines,
            "matched_count": matched_total,
            "levels": dict(level_counts),
            "top_errors": [{"message": m, "count": c} for m, c in error_messages.most_common(10)],
            "is_jsonl": is_jsonl_detected,
            "jsonl_columns": jsonl_columns,
            "jsonl_preview": jsonl_rows[:30],
            "matched_lines": filtered,
            "truncated_matches": matched_total > len(filtered),
        }

    @classmethod
    def export_filtered_log_file(
        cls,
        src_path: Path,
        dst_path: Path,
        *,
        keyword: str = "",
        use_regex: bool = False,
        level_filter: str = "ALL",
    ) -> int:
        """流式导出大日志文件中全部命中的行到目标文件（即使命中百万行，内存依然恒定 < 8MB）。"""
        src = Path(src_path).expanduser().resolve()
        dst = Path(dst_path).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        regex = re.compile(keyword, re.IGNORECASE) if (keyword and use_regex) else None
        kw_low = keyword.lower()
        lvl_target = (level_filter or "ALL").strip().upper()
        written_lines = 0
        dummy_jsonl: list[dict[str, Any]] = []

        with src.open("rb", buffering=1024 * 1024) as rf, dst.open("wb", buffering=1024 * 1024) as wf:
            for raw_line in rf:
                ln = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not ln or ln.isspace():
                    continue
                if lvl_target != "ALL":
                    lvl = cls._classify_log_line(ln, dummy_jsonl, parse_json_sample=False)
                    if lvl != lvl_target:
                        continue
                if keyword:
                    if regex:
                        if not regex.search(ln):
                            continue
                    elif kw_low not in ln.lower():
                        continue
                wf.write((ln + "\n").encode("utf-8"))
                written_lines += 1
        return written_lines

    # ==================== 6. HTML/CSS/JS 压缩格式化与 CSS 效果生成 ====================

    @classmethod
    def minify_html(cls, html: str) -> str:
        s = re.sub(r"<!--[\s\S]*?-->", "", html or "")
        s = re.sub(r">\s+<", "><", s)
        return re.sub(r"\s{2,}", " ", s).strip()

    @classmethod
    def strip_html_tags(cls, html: str) -> str:
        class _TextExtractor(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.parts: list[str] = []
                self._skip = False

            def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
                if tag.lower() in ("script", "style"):
                    self._skip = True

            def handle_endtag(self, tag: str) -> None:
                if tag.lower() in ("script", "style"):
                    self._skip = False
                elif tag.lower() in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"):
                    self.parts.append("\n")

            def handle_data(self, data: str) -> None:
                if not self._skip and data.strip():
                    self.parts.append(data.strip() + " ")

        p = _TextExtractor()
        p.feed(html or "")
        return re.sub(r"\n{3,}", "\n\n", "".join(p.parts)).strip()

    @classmethod
    def minify_css(cls, css: str) -> str:
        s = re.sub(r"/\*[\s\S]*?\*/", "", css or "")
        s = re.sub(r"\s+", " ", s)
        s = re.sub(r"\s*([{}:;,>~+])\s*", r"\1", s)
        s = s.replace(";}", "}")
        return s.strip()

    @classmethod
    def format_css(cls, css: str) -> str:
        mini = cls.minify_css(css)
        out = mini.replace("{", " {\n  ").replace(";", ";\n  ").replace("}", "\n}\n")
        out = re.sub(r"\n  \n}", "\n}", out)
        return out.strip()

    @classmethod
    def minify_js(cls, js: str) -> str:
        """安全精简 JS：逐字符识别字符串/模板字符串/正则字面量，精准移除块注释与行尾单行注释。"""
        src = js or ""
        out: list[str] = []
        i, n = 0, len(src)
        state = "code"  # code | sq | dq | tpl | regex
        prev_sig = ""   # 上一个非空白有效字符，用于区分除法 / 与正则 /.../
        while i < n:
            ch = src[i]
            nxt = src[i + 1] if i + 1 < n else ""
            if state in ("sq", "dq", "tpl"):
                out.append(ch)
                if ch == "\\" and i + 1 < n:
                    out.append(nxt)
                    i += 2
                    continue
                if (state == "sq" and ch == "'") or (state == "dq" and ch == '"') or (state == "tpl" and ch == "`"):
                    state = "code"
                    prev_sig = ch
                i += 1
                continue
            if state == "regex":
                out.append(ch)
                if ch == "\\" and i + 1 < n:
                    out.append(nxt)
                    i += 2
                    continue
                if ch == "/":
                    state = "code"
                    prev_sig = "/"
                i += 1
                continue
            # state == "code"
            if ch == "/" and nxt == "*":
                end = src.find("*/", i + 2)
                if end == -1:
                    break
                out.append(" ")
                i = end + 2
                continue
            if ch == "/" and nxt == "/":
                nl = src.find("\n", i + 2)
                if nl == -1:
                    break
                out.append("\n")
                i = nl + 1
                continue
            if ch == "'":
                state = "sq"
                out.append(ch)
                i += 1
                continue
            if ch == '"':
                state = "dq"
                out.append(ch)
                i += 1
                continue
            if ch == "`":
                state = "tpl"
                out.append(ch)
                i += 1
                continue
            if ch == "/" and (not prev_sig or prev_sig in "=(:,[!&|?;{}+-*~^%<>"):
                state = "regex"
                out.append(ch)
                i += 1
                continue
            out.append(ch)
            if not ch.isspace():
                prev_sig = ch
            i += 1
        lines = [ln.strip() for ln in "".join(out).splitlines() if ln.strip()]
        return "\n".join(lines)

    @classmethod
    def generate_css_effect(
        cls,
        effect: str = "glassmorphism",
        color1: str = "#667EEA",
        color2: str = "#764BA2",
        angle: int = 135,
        blur: int = 16,
        radius: int = 16,
    ) -> str:
        ef = (effect or "glassmorphism").strip().lower()
        if ef == "gradient":
            return (
                ".gradient-box {\n"
                f"  background: linear-gradient({int(angle)}deg, {color1} 0%, {color2} 100%);\n"
                f"  border-radius: {int(radius)}px;\n"
                "}"
            )
        if ef == "box_shadow":
            return (
                ".elevated-card {\n"
                f"  border-radius: {int(radius)}px;\n"
                f"  box-shadow: 0 10px {int(blur) * 2}px -5px rgba(0, 0, 0, 0.2),\n"
                f"              0 4px {int(blur)}px -2px rgba(0, 0, 0, 0.1);\n"
                "}"
            )
        return (
            ".glass-card {\n"
            "  background: rgba(255, 255, 255, 0.16);\n"
            f"  backdrop-filter: blur({int(blur)}px);\n"
            f"  -webkit-backdrop-filter: blur({int(blur)}px);\n"
            f"  border-radius: {int(radius)}px;\n"
            "  border: 1px solid rgba(255, 255, 255, 0.28);\n"
            "  box-shadow: 0 8px 32px rgba(31, 38, 135, 0.18);\n"
            "}"
        )
