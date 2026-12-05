# -*- coding: utf-8 -*-
"""零新增依赖开发者扩展工具服务模块。

基于 Python 标准库 (ssl, socket, ipaddress, json, shlex, urllib.parse) 与项目已有 cryptography，提供：
1. SSL/TLS 证书在线探测与 PEM 证书解析
2. IP / CIDR 子网计算、子网拆分与 IP 归属检测
3. JSON → TypeScript / Python Dataclass / Pydantic / Go / Java 代码模型生成
4. cURL ↔ Python httpx / requests / JS fetch / axios / Go 代码互转
"""

from __future__ import annotations

import ipaddress
import json
import re
import shlex
import socket
import ssl
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse


def _pascal_case(name: str, fallback: str = "Item") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", " ", name or "").strip()
    if not cleaned:
        return fallback
    parts = [p[0].upper() + p[1:] if p else "" for p in cleaned.split()]
    res = "".join(parts)
    if res and res[0].isdigit():
        res = f"Model{res}"
    return res or fallback


def _snake_case(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    res = re.sub(r"[^a-zA-Z0-9_]", "_", s2).lower().strip("_")
    if not res or res[0].isdigit():
        res = f"field_{res}" if res else "field"
    return res


def _camel_case(name: str) -> str:
    pc = _pascal_case(name, "field")
    return pc[0].lower() + pc[1:] if pc else "field"


class DevExtraService:
    """零依赖开发者扩展工具服务。"""

    # ------------------------------------------------------------------
    # 1. SSL / TLS Certificate Inspector
    # ------------------------------------------------------------------

    @staticmethod
    def parse_pem_certificate(pem_text: str) -> dict[str, Any]:
        """解析 PEM 格式 X.509 证书详情。"""
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes

        raw = (pem_text or "").strip().encode("utf-8")
        if b"-----BEGIN CERTIFICATE-----" not in raw:
            raise ValueError("未检测到有效的 PEM 证书（需包含 -----BEGIN CERTIFICATE-----）")
        cert = x509.load_pem_x509_certificate(raw)

        def _name_dict(name: x509.Name) -> dict[str, str]:
            out: dict[str, str] = {}
            for attr in name:
                key = attr.oid._name or attr.oid.dotted_string
                out[key] = str(attr.value)
            return out

        sans: list[str] = []
        try:
            ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
            sans = [str(v) for v in ext.value.get_values_for_type(x509.DNSName)]
            sans.extend(str(v) for v in ext.value.get_values_for_type(x509.IPAddress))
        except x509.ExtensionNotFound:
            pass

        not_before = getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before.replace(tzinfo=timezone.utc)
        not_after = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        days_remaining = int((not_after - now).total_seconds() // 86400)

        pub = cert.public_key()
        key_type = type(pub).__name__.lstrip("_")
        key_size = getattr(pub, "key_size", None)
        sha256_fp = cert.fingerprint(hashes.SHA256()).hex(":").upper()

        return {
            "subject": _name_dict(cert.subject),
            "issuer": _name_dict(cert.issuer),
            "common_name": _name_dict(cert.subject).get("commonName", ""),
            "san": sans,
            "not_before": not_before.isoformat(),
            "not_after": not_after.isoformat(),
            "days_remaining": days_remaining,
            "is_expired": now > not_after,
            "serial_hex": hex(cert.serial_number),
            "sha256_fingerprint": sha256_fp,
            "key_type": key_type,
            "key_size": key_size,
            "signature_algorithm": getattr(cert.signature_algorithm_oid, "_name", str(cert.signature_algorithm_oid)),
        }

    def inspect_remote_certificate(
        self,
        host: str,
        port: int = 443,
        timeout: float = 8.0,
    ) -> dict[str, Any]:
        """连接远端 TLS 服务并解析其服务端证书。"""
        target = (host or "").strip()
        if "://" in target:
            parsed = urlparse(target)
            target = parsed.hostname or target
            if parsed.port:
                port = parsed.port
        if ":" in target and target.count(":") == 1:
            h_part, p_part = target.split(":", 1)
            if p_part.isdigit():
                target = h_part
                port = int(p_part)
        if not target:
            raise ValueError("请输入域名或主机名")

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((target, int(port)), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=target) as ssock:
                der_cert = ssock.getpeercert(binary_form=True)
                tls_version = ssock.version()
                cipher = ssock.cipher()

        if not der_cert:
            raise RuntimeError("未获取到服务端证书")
        pem_text = ssl.DER_cert_to_PEM_cert(der_cert)
        info = self.parse_pem_certificate(pem_text)
        info.update({
            "host": target,
            "port": int(port),
            "tls_version": tls_version,
            "cipher": cipher[0] if cipher else "",
            "pem": pem_text,
        })
        return info

    # ------------------------------------------------------------------
    # 2. IP / CIDR Subnet Calculator
    # ------------------------------------------------------------------

    @staticmethod
    def calculate_subnet(cidr: str) -> dict[str, Any]:
        """计算 IPv4 / IPv6 CIDR 子网详情。"""
        text = (cidr or "").strip()
        if not text:
            raise ValueError("请输入 IP 或 CIDR，如 192.168.1.10/24")
        iface = ipaddress.ip_interface(text)
        net = iface.network

        if net.version == 4:
            if net.prefixlen >= 31:
                first_host = str(net.network_address)
                last_host = str(net.broadcast_address)
                usable = net.num_addresses
            else:
                first_host = str(ipaddress.IPv4Address(int(net.network_address) + 1))
                last_host = str(ipaddress.IPv4Address(int(net.broadcast_address) - 1))
                usable = max(0, net.num_addresses - 2)
            binary_ip = ".".join(f"{int(o):08b}" for o in str(iface.ip).split("."))
            binary_mask = ".".join(f"{int(o):08b}" for o in str(net.netmask).split("."))
            broadcast = str(net.broadcast_address)
        else:
            first_host = str(net.network_address)
            last_host = str(net[-1])
            usable = net.num_addresses
            binary_ip = format(int(iface.ip), "0128b")
            binary_mask = format(int(net.netmask), "0128b")
            broadcast = "-"

        return {
            "version": net.version,
            "input": str(iface),
            "ip": str(iface.ip),
            "cidr": str(net),
            "network": str(net.network_address),
            "broadcast": broadcast,
            "netmask": str(net.netmask),
            "hostmask": str(net.hostmask),
            "prefixlen": net.prefixlen,
            "num_addresses": net.num_addresses,
            "usable_hosts": usable,
            "first_host": first_host,
            "last_host": last_host,
            "is_private": iface.ip.is_private,
            "is_global": iface.ip.is_global,
            "is_loopback": iface.ip.is_loopback,
            "binary_ip": binary_ip,
            "binary_mask": binary_mask,
        }

    @staticmethod
    def split_subnet(cidr: str, new_prefix: int, limit: int = 256) -> list[dict[str, Any]]:
        """按目标掩码前缀划分子网。"""
        net = ipaddress.ip_network((cidr or "").strip(), strict=False)
        if new_prefix <= net.prefixlen or new_prefix > net.max_prefixlen:
            raise ValueError(f"新前缀长度必须在 {net.prefixlen + 1} 到 {net.max_prefixlen} 之间")
        subnets = []
        for idx, sub in enumerate(net.subnets(new_prefix=new_prefix)):
            if idx >= limit:
                break
            subnets.append({
                "cidr": str(sub),
                "network": str(sub.network_address),
                "broadcast": str(sub.broadcast_address) if sub.version == 4 else "-",
                "num_addresses": sub.num_addresses,
            })
        return subnets

    @staticmethod
    def check_ip_in_subnet(ip: str, cidr: str) -> dict[str, Any]:
        """判断给定 IP 是否属于目标 CIDR 网段。"""
        addr = ipaddress.ip_address((ip or "").strip())
        net = ipaddress.ip_network((cidr or "").strip(), strict=False)
        return {
            "ip": str(addr),
            "cidr": str(net),
            "in_subnet": addr in net,
        }

    # ------------------------------------------------------------------
    # 3. JSON -> Code Model Generator
    # ------------------------------------------------------------------

    def json_to_code(
        self,
        json_text: str,
        *,
        target: str = "typescript",
        root_name: str = "Root",
    ) -> str:
        """将 JSON 文本生成对应语言的数据结构/模型代码。"""
        data = json.loads((json_text or "").strip())
        root_cls = _pascal_case(root_name or "Root", "Root")
        models: dict[str, dict[str, tuple[str, bool]]] = {}
        order: list[str] = []

        def ensure_unique_name(base: str) -> str:
            cand = base
            idx = 2
            while cand in models:
                cand = f"{base}{idx}"
                idx += 1
            return cand

        def merge_object_list(items: list[dict[str, Any]], cls_hint: str) -> str:
            merged: dict[str, list[Any]] = {}
            for obj in items:
                for k in obj.keys():
                    merged.setdefault(k, [])
            for obj in items:
                for k, vals in merged.items():
                    vals.append(obj.get(k, _MISSING))

            cls_name = ensure_unique_name(_pascal_case(cls_hint, "Item"))
            models[cls_name] = {}
            fields: dict[str, tuple[str, bool]] = {}
            for k, vals in merged.items():
                optional = any(v is _MISSING or v is None for v in vals)
                non_null = [v for v in vals if v is not _MISSING and v is not None]
                if not non_null:
                    ftype = "any"
                else:
                    inferred = [infer_type(v, f"{cls_name}_{k}") for v in non_null]
                    unique_types = list(dict.fromkeys(inferred))
                    if len(unique_types) == 1:
                        ftype = unique_types[0]
                    elif set(unique_types) <= {"int", "float"}:
                        ftype = "float"
                    else:
                        ftype = "any"
                fields[k] = (ftype, optional)
            models[cls_name] = fields
            order.append(cls_name)
            return cls_name

        _MISSING = object()

        def infer_type(val: Any, hint: str) -> str:
            if val is None:
                return "any"
            if isinstance(val, bool):
                return "bool"
            if isinstance(val, int):
                return "int"
            if isinstance(val, float):
                return "float"
            if isinstance(val, str):
                return "str"
            if isinstance(val, dict):
                cls_name = ensure_unique_name(_pascal_case(hint, "Object"))
                models[cls_name] = {}
                fields: dict[str, tuple[str, bool]] = {}
                for k, v in val.items():
                    fields[k] = (infer_type(v, f"{hint}_{k}"), v is None)
                models[cls_name] = fields
                order.append(cls_name)
                return cls_name
            if isinstance(val, list):
                if not val:
                    return "list[any]"
                if all(isinstance(x, dict) for x in val):
                    elem = merge_object_list(val, f"{hint}Item")
                    return f"list[{elem}]"
                non_null = [x for x in val if x is not None]
                if not non_null:
                    return "list[any]"
                elem_types = list(dict.fromkeys(infer_type(x, f"{hint}Item") for x in non_null))
                elem = elem_types[0] if len(elem_types) == 1 else "any"
                return f"list[{elem}]"
            return "any"

        if isinstance(data, dict):
            infer_type(data, root_cls)
        elif isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
            merge_object_list(data, root_cls)
        else:
            root_type = infer_type(data, root_cls)
            if target == "typescript":
                return f"export type {root_cls} = {self._map_ts(root_type)};"
            return f"# Top-level JSON type: {root_type}"

        t = (target or "typescript").lower()
        if t == "typescript":
            return self._render_typescript(models, order)
        if t == "python_dataclass":
            return self._render_python_dataclass(models, order)
        if t == "python_pydantic":
            return self._render_python_pydantic(models, order)
        if t == "go":
            return self._render_go(models, order)
        if t == "java":
            return self._render_java(models, order)
        raise ValueError(f"不支持的目标语言: {target}")

    def _map_ts(self, ft_name: str) -> str:
        if ft_name.startswith("list[") and ft_name.endswith("]"):
            inner = ft_name[5:-1]
            return f"{self._map_ts(inner)}[]"
        return {"int": "number", "float": "number", "bool": "boolean", "str": "string", "any": "unknown"}.get(ft_name, ft_name)

    def _map_py(self, ft_name: str) -> str:
        if ft_name.startswith("list[") and ft_name.endswith("]"):
            inner = ft_name[5:-1]
            return f"list[{self._map_py(inner)}]"
        return {"any": "Any"}.get(ft_name, ft_name)

    def _map_go(self, ft_name: str) -> str:
        if ft_name.startswith("list[") and ft_name.endswith("]"):
            inner = ft_name[5:-1]
            return f"[]{self._map_go(inner)}"
        return {"int": "int64", "float": "float64", "bool": "bool", "str": "string", "any": "any"}.get(ft_name, ft_name)

    def _map_java(self, ft_name: str) -> str:
        if ft_name.startswith("list[") and ft_name.endswith("]"):
            inner = ft_name[5:-1]
            return f"List<{self._map_java(inner)}>"
        return {"int": "Long", "float": "Double", "bool": "Boolean", "str": "String", "any": "Object"}.get(ft_name, ft_name)

    def _render_typescript(self, models: dict, order: list[str]) -> str:
        blocks = []
        for cls_name in order:
            lines = [f"export interface {cls_name} {{"]
            for k, (ftype, opt) in models[cls_name].items():
                key_repr = k if re.match(r"^[a-zA-Z_$][a-zA-Z0-9_$]*$", k) else json.dumps(k)
                q = "?" if opt else ""
                lines.append(f"  {key_repr}{q}: {self._map_ts(ftype)};")
            lines.append("}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def _render_python_dataclass(self, models: dict, order: list[str]) -> str:
        blocks = ["from dataclasses import dataclass\nfrom typing import Any, Optional"]
        for cls_name in order:
            lines = ["@dataclass", f"class {cls_name}:"]
            fields = models[cls_name]
            if not fields:
                lines.append("    pass")
            else:
                # 必填放前，可选放后
                ordered = sorted(fields.items(), key=lambda kv: kv[1][1])
                for k, (ftype, opt) in ordered:
                    py_t = self._map_py(ftype)
                    fname = _snake_case(k)
                    if opt:
                        lines.append(f"    {fname}: Optional[{py_t}] = None")
                    else:
                        lines.append(f"    {fname}: {py_t}")
            blocks.append("\n".join(lines))
        return "\n\n\n".join(blocks)

    def _render_python_pydantic(self, models: dict, order: list[str]) -> str:
        blocks = ["from typing import Any, Optional\nfrom pydantic import BaseModel, Field"]
        for cls_name in order:
            lines = [f"class {cls_name}(BaseModel):"]
            fields = models[cls_name]
            if not fields:
                lines.append("    pass")
            else:
                for k, (ftype, opt) in fields.items():
                    py_t = self._map_py(ftype)
                    fname = _snake_case(k)
                    alias_part = f'alias="{k}"' if fname != k else ""
                    if opt:
                        inner = f"default=None, {alias_part}".strip(", ")
                        lines.append(f"    {fname}: Optional[{py_t}] = Field({inner})")
                    elif alias_part:
                        lines.append(f"    {fname}: {py_t} = Field({alias_part})")
                    else:
                        lines.append(f"    {fname}: {py_t}")
            blocks.append("\n".join(lines))
        return "\n\n\n".join(blocks)

    def _render_go(self, models: dict, order: list[str]) -> str:
        blocks = []
        for cls_name in order:
            lines = [f"type {cls_name} struct {{"]
            for k, (ftype, opt) in models[cls_name].items():
                go_t = self._map_go(ftype)
                if opt and not go_t.startswith(("[]", "*")) and go_t != "any":
                    go_t = f"*{go_t}"
                field_name = _pascal_case(k, "Field")
                omit = ",omitempty" if opt else ""
                lines.append(f'\t{field_name} {go_t} `json:"{k}{omit}"`')
            lines.append("}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def _render_java(self, models: dict, order: list[str]) -> str:
        blocks = ["import java.util.List;"]
        for cls_name in order:
            lines = [f"public class {cls_name} {{"]
            for k, (ftype, _) in models[cls_name].items():
                lines.append(f"    private {self._map_java(ftype)} {_camel_case(k)};")
            lines.append("}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    # ------------------------------------------------------------------
    # 4. cURL <-> Code Converter
    # ------------------------------------------------------------------

    @staticmethod
    def parse_curl(curl_command: str) -> dict[str, Any]:
        """解析 cURL 命令为结构化 HTTP 请求描述。"""
        raw = (curl_command or "").strip()
        if not raw:
            raise ValueError("请输入 cURL 命令")
        # 规范化行延续符
        raw = re.sub(r"\\\r?\n", " ", raw)
        raw = re.sub(r"\^\r?\n", " ", raw)
        tokens = shlex.split(raw)
        if not tokens:
            raise ValueError("无效的 cURL 命令")
        if tokens[0].lower() in ("curl", "curl.exe"):
            tokens = tokens[1:]

        method = ""
        url = ""
        headers: dict[str, str] = {}
        data_parts: list[str] = []
        form_fields: list[str] = []
        auth = ""
        insecure = False
        follow_redirects = False

        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in ("-X", "--request") and i + 1 < len(tokens):
                method = tokens[i + 1].upper()
                i += 2
            elif tok.startswith("-X") and len(tok) > 2:
                method = tok[2:].upper()
                i += 1
            elif tok in ("-H", "--header") and i + 1 < len(tokens):
                hline = tokens[i + 1]
                if ":" in hline:
                    k, v = hline.split(":", 1)
                    headers[k.strip()] = v.strip()
                i += 2
            elif tok in ("-d", "--data", "--data-raw", "--data-binary", "--data-urlencode") and i + 1 < len(tokens):
                data_parts.append(tokens[i + 1])
                i += 2
            elif tok in ("-F", "--form") and i + 1 < len(tokens):
                form_fields.append(tokens[i + 1])
                i += 2
            elif tok in ("-A", "--user-agent") and i + 1 < len(tokens):
                headers["User-Agent"] = tokens[i + 1]
                i += 2
            elif tok in ("-b", "--cookie") and i + 1 < len(tokens):
                headers["Cookie"] = tokens[i + 1]
                i += 2
            elif tok in ("-u", "--user") and i + 1 < len(tokens):
                auth = tokens[i + 1]
                i += 2
            elif tok in ("-k", "--insecure"):
                insecure = True
                i += 1
            elif tok in ("-L", "--location"):
                follow_redirects = True
                i += 1
            elif tok == "--url" and i + 1 < len(tokens):
                url = tokens[i + 1]
                i += 2
            elif tok.startswith(("http://", "https://")) and not url:
                url = tok
                i += 1
            elif tok.startswith("-") and i + 1 < len(tokens) and tok in ("--connect-timeout", "--max-time", "-m", "-x", "--proxy", "-o", "--output"):
                i += 2
            elif not tok.startswith("-") and not url:
                url = tok
                i += 1
            else:
                i += 1

        if not url:
            raise ValueError("未在 cURL 中找到 URL")

        body = "&".join(data_parts) if len(data_parts) > 1 else (data_parts[0] if data_parts else "")
        if not method:
            method = "POST" if (body or form_fields) else "GET"

        json_body = None
        if body:
            try:
                json_body = json.loads(body)
            except Exception:
                json_body = None

        return {
            "method": method,
            "url": url,
            "headers": headers,
            "body": body,
            "json_body": json_body,
            "form_fields": form_fields,
            "auth": auth,
            "insecure": insecure,
            "follow_redirects": follow_redirects,
        }

    def curl_to_code(self, curl_command: str, target: str = "python_httpx") -> str:
        """将 cURL 命令转换为各语言 HTTP 客户端代码。"""
        import base64

        req = self.parse_curl(curl_command)
        method = req["method"]
        url = req["url"]
        headers = dict(req["headers"])
        body = req["body"]
        json_body = req["json_body"]
        form_fields: list[str] = req.get("form_fields") or []
        auth_raw: str = req.get("auth") or ""
        t = (target or "python_httpx").lower()

        auth_pair: Optional[tuple[str, str]] = None
        if auth_raw:
            if ":" in auth_raw:
                u, p = auth_raw.split(":", 1)
            else:
                u, p = auth_raw, ""
            auth_pair = (u, p)

        # 解析 -F multipart 表单字段（区分普通字段与 @文件路径）
        form_data: dict[str, str] = {}
        form_files: dict[str, str] = {}
        for item in form_fields:
            if "=" in item:
                fk, fv = item.split("=", 1)
                fk, fv = fk.strip(), fv.strip()
                if fv.startswith("@"):
                    form_files[fk] = fv[1:]
                else:
                    form_data[fk] = fv

        if t in ("python_httpx", "python_requests"):
            is_httpx = t == "python_httpx"
            lines = ["import httpx" if is_httpx else "import requests", ""]
            if headers:
                lines.append(f"headers = {json.dumps(headers, ensure_ascii=False, indent=4)}")
            extra_args: list[str] = []
            if headers:
                extra_args.append("headers=headers")
            if auth_pair is not None:
                extra_args.append(f"auth={auth_pair!r}")
            if form_files or form_data:
                if form_data:
                    lines.append(f"data = {json.dumps(form_data, ensure_ascii=False, indent=4)}")
                    extra_args.append("data=data")
                if form_files:
                    f_entries = ", ".join(f"{k!r}: open({v!r}, 'rb')" for k, v in form_files.items())
                    lines.append(f"files = {{{f_entries}}}")
                    extra_args.append("files=files")
            elif json_body is not None:
                lines.append(f"payload = {json.dumps(json_body, ensure_ascii=False, indent=4)}")
                extra_args.append("json=payload")
            elif body:
                lines.append(f"data = {body!r}")
                extra_args.append("content=data" if is_httpx else "data=data")
            arg_suffix = (", " + ", ".join(extra_args)) if extra_args else ""
            if is_httpx:
                lines.append(f"with httpx.Client(verify={not req['insecure']}, follow_redirects={req['follow_redirects']}) as client:")
                lines.append(f"    resp = client.request({method!r}, {url!r}{arg_suffix})")
                lines.append("    print(resp.status_code, resp.text)")
            else:
                lines.append(f"resp = requests.request({method!r}, {url!r}{arg_suffix}, verify={not req['insecure']})")
                lines.append("print(resp.status_code, resp.text)")
            return "\n".join(lines)

        # 非 Python 目标将 -u Basic Auth 转为标准 Authorization 请求头
        if auth_pair is not None and not any(k.lower() == "authorization" for k in headers):
            token = base64.b64encode(f"{auth_pair[0]}:{auth_pair[1]}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {token}"

        if t == "js_fetch":
            pre_lines: list[str] = []
            opts: dict[str, Any] = {"method": method}
            if headers:
                opts["headers"] = headers
            if form_files or form_data:
                pre_lines.append("const formData = new FormData();")
                for fk, fv in form_data.items():
                    pre_lines.append(f"formData.append({json.dumps(fk)}, {json.dumps(fv)});")
                for fk, fp in form_files.items():
                    pre_lines.append(f"// 请替换为实际 File/Blob 对象: {fp}")
                    pre_lines.append(f"formData.append({json.dumps(fk)}, fileBlob, {json.dumps(Path(fp).name)});")
                opts_str = json.dumps(opts, ensure_ascii=False, indent=2)
                opts_str = opts_str[:-1].rstrip() + ",\n  \"body\": formData\n}"
            else:
                if body:
                    opts["body"] = body
                opts_str = json.dumps(opts, ensure_ascii=False, indent=2)
            prefix = ("\n".join(pre_lines) + "\n\n") if pre_lines else ""
            return (
                f"{prefix}const response = await fetch({json.dumps(url)}, {opts_str});\n"
                "const data = await response.text();\n"
                "console.log(response.status, data);"
            )

        if t == "js_axios":
            cfg: dict[str, Any] = {"method": method.lower(), "url": url}
            if headers:
                cfg["headers"] = headers
            if form_files or form_data:
                cfg["data"] = {**form_data, **{k: f"@{v}" for k, v in form_files.items()}}
            elif json_body is not None:
                cfg["data"] = json_body
            elif body:
                cfg["data"] = body
            return (
                "import axios from 'axios';\n\n"
                f"const response = await axios({json.dumps(cfg, ensure_ascii=False, indent=2)});\n"
                "console.log(response.status, response.data);"
            )

        if t == "go_http":
            body_expr = f"strings.NewReader({json.dumps(body)})" if body else "nil"
            imports = '"fmt"\n\t"io"\n\t"net/http"' + ('\n\t"strings"' if body else "")
            h_lines = "\n".join(f'\treq.Header.Set({json.dumps(k)}, {json.dumps(v)})' for k, v in headers.items())
            return (
                f"package main\n\nimport (\n\t{imports}\n)\n\nfunc main() {{\n"
                f"\treq, _ := http.NewRequest({json.dumps(method)}, {json.dumps(url)}, {body_expr})\n"
                + (h_lines + "\n" if h_lines else "")
                + "\tresp, err := http.DefaultClient.Do(req)\n\tif err != nil {\n\t\tpanic(err)\n\t}\n"
                + "\tdefer resp.Body.Close()\n\tbody, _ := io.ReadAll(resp.Body)\n\tfmt.Println(resp.StatusCode, string(body))\n}"
            )

        if t == "curl":
            parts = ["curl", "-X", shlex.quote((method or "GET").upper()), shlex.quote(url)]
            if auth_raw:
                parts.extend(["-u", shlex.quote(auth_raw)])
            for k, v in req["headers"].items():
                parts.extend(["-H", shlex.quote(f"{k}: {v}")])
            for ff in form_fields:
                parts.extend(["-F", shlex.quote(ff)])
            if body:
                parts.extend(["-d", shlex.quote(body)])
            return " ".join(parts)

        raise ValueError(f"不支持的目标代码格式: {target}")

    @staticmethod
    def request_to_curl(
        method: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        body: str = "",
    ) -> str:
        """将结构化请求反向生成标准 cURL 命令。"""
        parts = ["curl", "-X", shlex.quote((method or "GET").upper()), shlex.quote(url)]
        for k, v in (headers or {}).items():
            parts.extend(["-H", shlex.quote(f"{k}: {v}")])
        if body:
            parts.extend(["-d", shlex.quote(body)])
        return " ".join(parts)
