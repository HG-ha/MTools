# -*- coding: utf-8 -*-
"""零依赖系统与底层开发工具服务模块（进制位运算/密钥签名/chmod速查/端口进程）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import struct
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import psutil
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import NameOID


class DevSysService:
    """无新增依赖的系统与底层计算服务。"""

    _BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    _BASE62_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

    # ==================== 1. 进制转换、位运算、IEEE-754 与字节换算 ====================

    @classmethod
    def _encode_base_n(cls, num: int, alphabet: str) -> str:
        if num == 0:
            return alphabet[0]
        base = len(alphabet)
        neg = num < 0
        n = abs(num)
        chars: list[str] = []
        while n > 0:
            n, rem = divmod(n, base)
            chars.append(alphabet[rem])
        res = "".join(reversed(chars))
        return f"-{res}" if neg else res

    @classmethod
    def _decode_base_n(cls, text: str, alphabet: str) -> int:
        s = text.strip()
        if not s:
            raise ValueError("输入数值不能为空")
        neg = s.startswith("-")
        if neg:
            s = s[1:]
        base = len(alphabet)
        val = 0
        for ch in s:
            idx = alphabet.find(ch)
            if idx < 0:
                raise ValueError(f"包含非法字符 '{ch}' (Base{base})")
            val = val * base + idx
        return -val if neg else val

    @classmethod
    def parse_integer(cls, value: str, source_base: int = 10) -> int:
        """解析多种进制整数（支持 2/8/10/16/32/58/62）。"""
        s = (value or "").strip()
        if not s:
            raise ValueError("输入数值不能为空")
        if source_base in (2, 8, 10, 16):
            clean = s.replace("_", "").replace(" ", "")
            return int(clean, source_base)
        if source_base == 32:
            padded = s.upper() + "=" * ((8 - len(s) % 8) % 8)
            raw = base64.b32decode(padded)
            return int.from_bytes(raw, "big")
        if source_base == 58:
            return cls._decode_base_n(s, cls._BASE58_ALPHABET)
        if source_base == 62:
            return cls._decode_base_n(s, cls._BASE62_ALPHABET)
        raise ValueError(f"不支持的进制: {source_base}")

    @classmethod
    def convert_radix(cls, value: str, source_base: int = 10) -> dict[str, Any]:
        """转换整数到常用进制、Base32/58/62 及有符号补码视图。"""
        num = cls.parse_integer(value, source_base)
        abs_bytes_len = max(1, (abs(num).bit_length() + 7) // 8)
        raw_bytes = abs(num).to_bytes(abs_bytes_len, "big")
        b32 = base64.b32encode(raw_bytes).decode("ascii").rstrip("=")

        signed_views: dict[str, Optional[int]] = {}
        for bits in (8, 16, 32, 64):
            mask = (1 << bits) - 1
            if 0 <= num <= mask:
                half = 1 << (bits - 1)
                signed_views[f"int{bits}"] = num - (1 << bits) if num >= half else num
            elif -(1 << (bits - 1)) <= num < (1 << (bits - 1)):
                signed_views[f"int{bits}"] = num
            else:
                signed_views[f"int{bits}"] = None

        return {
            "dec": str(num),
            "bin": bin(num),
            "oct": oct(num),
            "hex": hex(num).upper().replace("0X", "0x"),
            "base32": b32 if num >= 0 else f"-{b32}",
            "base58": cls._encode_base_n(num, cls._BASE58_ALPHABET),
            "base62": cls._encode_base_n(num, cls._BASE62_ALPHABET),
            "bit_length": num.bit_length(),
            **signed_views,
        }

    @classmethod
    def bitwise_op(cls, a: str, b: str, op: str, base: int = 10) -> dict[str, Any]:
        """执行整型位运算: and / or / xor / not / shl / shr。"""
        lhs = cls.parse_integer(a, base)
        op_l = op.strip().lower()
        if op_l == "not":
            res = ~lhs
        else:
            rhs = cls.parse_integer(b, base)
            if op_l == "and":
                res = lhs & rhs
            elif op_l == "or":
                res = lhs | rhs
            elif op_l == "xor":
                res = lhs ^ rhs
            elif op_l == "shl":
                if rhs < 0 or rhs > 4096:
                    raise ValueError("左移位数应在 0-4096 之间")
                res = lhs << rhs
            elif op_l == "shr":
                if rhs < 0:
                    raise ValueError("右移位数不能为负数")
                res = lhs >> rhs
            else:
                raise ValueError(f"不支持的位运算: {op}")

        return {
            "op": op_l,
            "dec": str(res),
            "hex": hex(res),
            "bin": bin(res),
            "oct": oct(res),
        }

    @classmethod
    def float_to_ieee754(cls, value: float) -> dict[str, Any]:
        """展示 float32 与 float64 IEEE-754 二进制与十六进制表示。"""
        f32_bytes = struct.pack("!f", float(value))
        f32_int = int.from_bytes(f32_bytes, "big")
        f32_bin = f"{f32_int:032b}"

        f64_bytes = struct.pack("!d", float(value))
        f64_int = int.from_bytes(f64_bytes, "big")
        f64_bin = f"{f64_int:064b}"
        return {
            "value": value,
            "float32": {
                "hex": f"0x{f32_bytes.hex().upper()}",
                "bin": f"{f32_bin[0]} {f32_bin[1:9]} {f32_bin[9:]}",
                "sign": f32_bin[0],
                "exponent": f32_bin[1:9],
                "mantissa": f32_bin[9:],
            },
            "float64": {
                "hex": f"0x{f64_bytes.hex().upper()}",
                "bin": f"{f64_bin[0]} {f64_bin[1:12]} {f64_bin[12:]}",
                "sign": f64_bin[0],
                "exponent": f64_bin[1:12],
                "mantissa": f64_bin[12:],
            },
        }

    _BYTE_MULTIPLIERS: dict[str, float] = {
        "bit": 0.125,
        "B": 1.0,
        "KB": 1000.0,
        "MB": 1000.0 ** 2,
        "GB": 1000.0 ** 3,
        "TB": 1000.0 ** 4,
        "KiB": 1024.0,
        "MiB": 1024.0 ** 2,
        "GiB": 1024.0 ** 3,
        "TiB": 1024.0 ** 4,
        "Kbps": 1000.0 / 8.0,
        "Mbps": (1000.0 ** 2) / 8.0,
        "Gbps": (1000.0 ** 3) / 8.0,
    }

    @classmethod
    def convert_byte_size(cls, value: float, unit: str = "MB") -> dict[str, Any]:
        """在 bit / B / SI(KB..TB) / IEC(KiB..TiB) / 速率单位之间换算。"""
        if unit not in cls._BYTE_MULTIPLIERS:
            raise ValueError(f"不支持的存储单位: {unit}")
        total_bytes = float(value) * cls._BYTE_MULTIPLIERS[unit]
        return {
            k: round(total_bytes / mult, 6) if mult > 1 else round(total_bytes / mult, 2)
            for k, mult in cls._BYTE_MULTIPLIERS.items()
        }

    # ==================== 2. 非对称密钥对 / SSH 指纹 / HMAC / 自签名证书 ====================

    @classmethod
    def _ssh_fingerprints(cls, public_key: Any) -> tuple[str, str]:
        openssh_bytes = public_key.public_bytes(
            encoding=serialization.Encoding.OpenSSH,
            format=serialization.PublicFormat.OpenSSH,
        )
        parts = openssh_bytes.split(b" ", 2)
        key_blob = base64.b64decode(parts[1])
        sha256_b64 = base64.b64encode(hashlib.sha256(key_blob).digest()).decode("ascii").rstrip("=")
        md5_hex = hashlib.md5(key_blob).hexdigest()  # noqa: S324
        md5_colon = ":".join(md5_hex[i : i + 2] for i in range(0, len(md5_hex), 2))
        return f"SHA256:{sha256_b64}", f"MD5:{md5_colon}"

    @classmethod
    def generate_keypair(
        cls,
        algorithm: str = "ed25519",
        comment: str = "mtools@local",
        passphrase: str = "",
    ) -> dict[str, Any]:
        """生成 Ed25519 / RSA / ECDSA 非对称密钥对（OpenSSH + PEM）。"""
        algo = (algorithm or "ed25519").strip().lower()
        if algo == "ed25519":
            priv = ed25519.Ed25519PrivateKey.generate()
        elif algo == "rsa2048":
            priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        elif algo == "rsa4096":
            priv = rsa.generate_private_key(public_exponent=65537, key_size=4096)
        elif algo == "ecdsa_p256":
            priv = ec.generate_private_key(ec.SECP256R1())
        elif algo == "ecdsa_p384":
            priv = ec.generate_private_key(ec.SECP384R1())
        else:
            raise ValueError(f"不支持的密钥算法: {algorithm}")

        pub = priv.public_key()
        enc_algo = (
            serialization.BestAvailableEncryption(passphrase.encode("utf-8"))
            if passphrase
            else serialization.NoEncryption()
        )
        priv_format = (
            serialization.PrivateFormat.OpenSSH
            if algo == "ed25519" and not passphrase
            else serialization.PrivateFormat.PKCS8
        )
        pem_priv = priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=priv_format,
            encryption_algorithm=enc_algo,
        ).decode("utf-8")
        pem_pub = pub.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("utf-8")
        ssh_pub = pub.public_bytes(
            encoding=serialization.Encoding.OpenSSH,
            format=serialization.PublicFormat.OpenSSH,
        ).decode("utf-8")
        if comment.strip():
            ssh_pub = f"{ssh_pub} {comment.strip()}"

        fp_sha256, fp_md5 = cls._ssh_fingerprints(pub)
        return {
            "algorithm": algo,
            "openssh_public": ssh_pub,
            "pem_public": pem_pub,
            "pem_private": pem_priv,
            "fingerprint_sha256": fp_sha256,
            "fingerprint_md5": fp_md5,
        }

    @classmethod
    def inspect_key(cls, key_text: str) -> dict[str, Any]:
        """解析 OpenSSH 公钥、PEM 公钥或 PEM 私钥并计算指纹。"""
        raw = (key_text or "").strip().encode("utf-8")
        if not raw:
            raise ValueError("密钥文本不能为空")

        is_private = b"PRIVATE KEY" in raw
        if is_private:
            priv = serialization.load_pem_private_key(raw, password=None)
            pub = priv.public_key()
        elif raw.startswith(b"ssh-") or raw.startswith(b"ecdsa-"):
            pub = serialization.load_ssh_public_key(raw)
        else:
            pub = serialization.load_pem_public_key(raw)

        key_type = type(pub).__name__.replace("_", "").replace("PublicKey", "")
        key_size = getattr(pub, "key_size", 256 if isinstance(pub, ed25519.Ed25519PublicKey) else None)
        ssh_pub = pub.public_bytes(
            encoding=serialization.Encoding.OpenSSH,
            format=serialization.PublicFormat.OpenSSH,
        ).decode("utf-8")
        fp_sha256, fp_md5 = cls._ssh_fingerprints(pub)
        return {
            "key_type": key_type,
            "key_size": key_size,
            "is_private": is_private,
            "fingerprint_sha256": fp_sha256,
            "fingerprint_md5": fp_md5,
            "openssh_public": ssh_pub,
        }

    @classmethod
    def compute_hmac(cls, message: str, secret: str, algorithm: str = "sha256") -> dict[str, str]:
        """计算 HMAC-SHA256/SHA512/SHA1/MD5 签名。"""
        algo = algorithm.strip().lower()
        algo_map = {
            "sha256": hashlib.sha256,
            "sha512": hashlib.sha512,
            "sha1": hashlib.sha1,
            "md5": hashlib.md5,
        }
        if algo not in algo_map:
            raise ValueError(f"不支持的 HMAC 算法: {algorithm}")
        digest = hmac.new(secret.encode("utf-8"), message.encode("utf-8"), algo_map[algo]).digest()
        return {
            "algorithm": algo,
            "hex": digest.hex(),
            "base64": base64.b64encode(digest).decode("ascii"),
        }

    @classmethod
    def generate_self_signed_cert(
        cls,
        common_name: str = "localhost",
        san_list: Optional[list[str]] = None,
        days: int = 365,
    ) -> dict[str, Any]:
        """生成用于本地 HTTPS 开发的 RSA-2048 自签名 TLS 证书与私钥 PEM。"""
        cn = (common_name or "localhost").strip()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, cn),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "MTools Local Dev"),
        ])

        san_entries: list[x509.GeneralName] = []
        raw_sans = san_list if san_list else [cn, "127.0.0.1"]
        for item in raw_sans:
            item = item.strip()
            if not item:
                continue
            try:
                ip_obj = ipaddress.ip_address(item)
                san_entries.append(x509.IPAddress(ip_obj))
            except ValueError:
                san_entries.append(x509.DNSName(item))

        now = datetime.now(timezone.utc)
        valid_days = max(1, min(int(days), 3650))
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=valid_days))
            .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256())
        )
        cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")
        key_pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("utf-8")
        return {
            "common_name": cn,
            "san": [str(s) for s in raw_sans if s.strip()],
            "valid_days": valid_days,
            "cert_pem": cert_pem,
            "private_key_pem": key_pem,
            "sha256_fingerprint": cert.fingerprint(hashes.SHA256()).hex(":").upper(),
        }

    # ==================== 3. chmod 权限与开发速查表 ====================

    @classmethod
    def chmod_from_octal(cls, octal: str) -> dict[str, Any]:
        """根据八进制权限字符串（如 755 / 0644 / 4755）计算 rwx 与命令。"""
        clean = (octal or "").strip()
        if not re.fullmatch(r"[0-7]{3,4}", clean):
            raise ValueError("八进制权限需为 3~4 位 0-7 数字，如 755 或 4755")
        if len(clean) == 3:
            clean = "0" + clean

        special = int(clean[0], 8)
        o_d, g_d, t_d = int(clean[1], 8), int(clean[2], 8), int(clean[3], 8)
        return cls.chmod_from_flags(
            owner=(bool(o_d & 4), bool(o_d & 2), bool(o_d & 1)),
            group=(bool(g_d & 4), bool(g_d & 2), bool(g_d & 1)),
            other=(bool(t_d & 4), bool(t_d & 2), bool(t_d & 1)),
            suid=bool(special & 4),
            sgid=bool(special & 2),
            sticky=bool(special & 1),
        )

    @classmethod
    def chmod_from_flags(
        cls,
        owner: tuple[bool, bool, bool],
        group: tuple[bool, bool, bool],
        other: tuple[bool, bool, bool],
        suid: bool = False,
        sgid: bool = False,
        sticky: bool = False,
    ) -> dict[str, Any]:
        """由布尔权限矩阵生成八进制、符号串与 chmod 命令。"""
        def _bits_digit(bits: tuple[bool, bool, bool]) -> int:
            return (4 if bits[0] else 0) + (2 if bits[1] else 0) + (1 if bits[2] else 0)

        def _bits_rwx(bits: tuple[bool, bool, bool], spec_bit: bool, spec_ch: tuple[str, str]) -> str:
            r = "r" if bits[0] else "-"
            w = "w" if bits[1] else "-"
            if spec_bit:
                x = spec_ch[0] if bits[2] else spec_ch[1]
            else:
                x = "x" if bits[2] else "-"
            return r + w + x

        sp = (4 if suid else 0) + (2 if sgid else 0) + (1 if sticky else 0)
        o_d, g_d, t_d = _bits_digit(owner), _bits_digit(group), _bits_digit(other)
        oct3 = f"{o_d}{g_d}{t_d}"
        oct4 = f"{sp}{oct3}"
        oct_display = oct4 if sp > 0 else oct3

        symbolic = (
            _bits_rwx(owner, suid, ("s", "S"))
            + _bits_rwx(group, sgid, ("s", "S"))
            + _bits_rwx(other, sticky, ("t", "T"))
        )

        def _cmd_part(role: str, bits: tuple[bool, bool, bool]) -> str:
            chars = ("r" if bits[0] else "") + ("w" if bits[1] else "") + ("x" if bits[2] else "")
            return f"{role}={chars}" if chars else f"{role}-rwx"

        symbolic_cmd = ",".join([_cmd_part("u", owner), _cmd_part("g", group), _cmd_part("o", other)])
        return {
            "octal": oct_display,
            "octal_full": oct4,
            "symbolic": symbolic,
            "symbolic_cmd": symbolic_cmd,
            "command": f"chmod {oct_display} <file>",
            "matrix": {
                "owner": {"r": owner[0], "w": owner[1], "x": owner[2], "digit": o_d},
                "group": {"r": group[0], "w": group[1], "x": group[2], "digit": g_d},
                "other": {"r": other[0], "w": other[1], "x": other[2], "digit": t_d},
                "special": {"suid": suid, "sgid": sgid, "sticky": sticky, "digit": sp},
            },
        }

    HTTP_STATUS_CODES: list[dict[str, str]] = [
        {"code": "200", "title": "OK", "desc": "请求成功，服务器已返回请求的资源"},
        {"code": "201", "title": "Created", "desc": "请求成功并创建了新资源（POST/PUT）"},
        {"code": "204", "title": "No Content", "desc": "请求成功，响应不含实体内容（常见于 DELETE）"},
        {"code": "301", "title": "Moved Permanently", "desc": "资源已永久重定向到新 URI"},
        {"code": "302", "title": "Found", "desc": "资源临时重定向"},
        {"code": "304", "title": "Not Modified", "desc": "客户端缓存仍有效，无需重新传输"},
        {"code": "307", "title": "Temporary Redirect", "desc": "临时重定向且保持原 HTTP 方法不变"},
        {"code": "308", "title": "Permanent Redirect", "desc": "永久重定向且保持原 HTTP 方法不变"},
        {"code": "400", "title": "Bad Request", "desc": "客户端请求语法、参数校验或编码错误"},
        {"code": "401", "title": "Unauthorized", "desc": "缺少身份认证凭据或 Token 无效/过期"},
        {"code": "403", "title": "Forbidden", "desc": "服务器理解请求但拒绝授权访问"},
        {"code": "404", "title": "Not Found", "desc": "目标资源或路由不存在"},
        {"code": "405", "title": "Method Not Allowed", "desc": "当前接口不支持该 HTTP 方法"},
        {"code": "408", "title": "Request Timeout", "desc": "服务器等待客户端请求超时"},
        {"code": "409", "title": "Conflict", "desc": "请求与服务器当前资源状态冲突（如唯一键重复）"},
        {"code": "413", "title": "Payload Too Large", "desc": "请求体超过服务器限制大小"},
        {"code": "415", "title": "Unsupported Media Type", "desc": "请求 Content-Type 不受支持"},
        {"code": "422", "title": "Unprocessable Entity", "desc": "请求格式正确但语义/字段校验失败"},
        {"code": "429", "title": "Too Many Requests", "desc": "触发接口限流（Rate Limit）"},
        {"code": "500", "title": "Internal Server Error", "desc": "服务器内部未捕获异常"},
        {"code": "502", "title": "Bad Gateway", "desc": "网关或代理从上游收到无效响应"},
        {"code": "503", "title": "Service Unavailable", "desc": "服务过载或维护中，暂时不可用"},
        {"code": "504", "title": "Gateway Timeout", "desc": "网关或代理等待上游响应超时"},
    ]

    COMMON_MIME_TYPES: list[dict[str, str]] = [
        {"ext": ".json", "mime": "application/json", "desc": "JSON 数据"},
        {"ext": ".html", "mime": "text/html; charset=utf-8", "desc": "HTML 网页"},
        {"ext": ".css", "mime": "text/css", "desc": "CSS 样式表"},
        {"ext": ".js", "mime": "application/javascript", "desc": "JavaScript 脚本"},
        {"ext": ".txt", "mime": "text/plain; charset=utf-8", "desc": "纯文本"},
        {"ext": ".xml", "mime": "application/xml", "desc": "XML 文档"},
        {"ext": ".csv", "mime": "text/csv", "desc": "CSV 表格"},
        {"ext": ".svg", "mime": "image/svg+xml", "desc": "SVG 矢量图"},
        {"ext": ".png", "mime": "image/png", "desc": "PNG 位图"},
        {"ext": ".jpg/.jpeg", "mime": "image/jpeg", "desc": "JPEG 图片"},
        {"ext": ".webp", "mime": "image/webp", "desc": "WebP 图片"},
        {"ext": ".pdf", "mime": "application/pdf", "desc": "PDF 文档"},
        {"ext": ".docx", "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "desc": "Word DOCX"},
        {"ext": ".zip", "mime": "application/zip", "desc": "ZIP 压缩包"},
        {"ext": ".mp3", "mime": "audio/mpeg", "desc": "MP3 音频"},
        {"ext": ".mp4", "mime": "video/mp4", "desc": "MP4 视频"},
        {"ext": ".wasm", "mime": "application/wasm", "desc": "WebAssembly 模块"},
        {"ext": "表单", "mime": "application/x-www-form-urlencoded", "desc": "URL 编码表单"},
        {"ext": "上传", "mime": "multipart/form-data", "desc": "文件上传表单"},
        {"ext": "流", "mime": "application/octet-stream", "desc": "任意二进制下载流"},
    ]

    COMMON_REGEX_SNIPPETS: list[dict[str, str]] = [
        {"name": "邮箱 Email", "pattern": r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$", "desc": "常见电子邮箱格式"},
        {"name": "中国大陆手机号", "pattern": r"^1[3-9]\d{9}$", "desc": "11 位手机号码"},
        {"name": "中国身份证号 (18位)", "pattern": r"^[1-9]\d{5}(19|20)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{3}[\dXx]$", "desc": "18 位公民身份号码"},
        {"name": "IPv4 地址", "pattern": r"^(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)$", "desc": "点分十进制 IPv4"},
        {"name": "HTTP/HTTPS URL", "pattern": r"^https?://[^\s/$.?#].[^\s]*$", "desc": "常见 Web URL"},
        {"name": "UUID v4", "pattern": r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", "desc": "标准 UUIDv4"},
        {"name": "日期 YYYY-MM-DD", "pattern": r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$", "desc": "ISO 日期"},
        {"name": "语义化版本号 SemVer", "pattern": r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$", "desc": "如 v1.2.3-beta.1"},
        {"name": "十六进制颜色 HEX", "pattern": r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$", "desc": "RGB / RRGGBB / RRGGBBAA"},
        {"name": "中文字符", "pattern": r"[\u4e00-\u9fff]+", "desc": "匹配连续汉字"},
        {"name": "强密码", "pattern": r"^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[^A-Za-z0-9]).{8,}$", "desc": "至少8位含大小写数字特殊字符"},
    ]

    @classmethod
    def search_cheatsheet(cls, category: str, query: str = "") -> list[dict[str, str]]:
        """按类别与关键字检索速查表（http / mime / regex）。"""
        cat = category.strip().lower()
        table = {
            "http": cls.HTTP_STATUS_CODES,
            "mime": cls.COMMON_MIME_TYPES,
            "regex": cls.COMMON_REGEX_SNIPPETS,
        }.get(cat)
        if table is None:
            raise ValueError(f"不支持的速查类别: {category}")
        q = (query or "").strip().lower()
        if not q:
            return list(table)
        return [
            row for row in table
            if any(q in str(v).lower() for v in row.values())
        ]

    # ==================== 4. 本机端口占用与系统进程监测 ====================

    @classmethod
    def list_listening_ports(
        cls,
        filter_text: str = "",
        listen_only: bool = True,
        protocol: str = "all",
    ) -> list[dict[str, Any]]:
        """列出本机 TCP/UDP 端口与对应进程，兼容 macOS 非 root 权限限制。"""
        import socket

        proto_filter = protocol.strip().lower()
        kw = (filter_text or "").strip().lower()
        records: list[dict[str, Any]] = []
        seen: set[tuple[str, str, int, Optional[int]]] = set()

        def _proto_name(conn_type: int) -> str:
            if conn_type == socket.SOCK_STREAM:
                return "TCP"
            if conn_type == socket.SOCK_DGRAM:
                return "UDP"
            return str(conn_type)

        def _append_conn(conn: Any, proc_name: str = "", cmdline: str = "", pid_override: Optional[int] = None) -> None:
            if not conn.laddr:
                return
            pname = _proto_name(conn.type)
            if proto_filter in ("tcp", "udp") and pname.lower() != proto_filter:
                return
            status = getattr(conn, "status", "") or ("UDP" if pname == "UDP" else "")
            if listen_only and pname == "TCP" and status != "LISTEN":
                return

            port = int(getattr(conn.laddr, "port", 0))
            local_ip = getattr(conn.laddr, "ip", "")
            raddr = ""
            if getattr(conn, "raddr", None):
                raddr = f"{conn.raddr.ip}:{conn.raddr.port}"
            pid = pid_override if pid_override is not None else getattr(conn, "pid", None)

            dedup_key = (pname, local_ip, port, pid)
            if dedup_key in seen:
                return
            seen.add(dedup_key)

            if not proc_name and pid:
                try:
                    p = psutil.Process(pid)
                    proc_name = p.name()
                    if not cmdline:
                        cmdline = " ".join(p.cmdline()[:6])
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    proc_name = proc_name or "<restricted>"

            entry = {
                "port": port,
                "protocol": pname,
                "local_addr": f"{local_ip}:{port}",
                "remote_addr": raddr,
                "status": status,
                "pid": pid,
                "name": proc_name or "-",
                "cmdline": cmdline,
            }
            if kw:
                haystack = f"{port} {pname} {entry['local_addr']} {status} {pid or ''} {entry['name']} {cmdline}".lower()
                if kw not in haystack:
                    return
            records.append(entry)

        try:
            for conn in psutil.net_connections(kind="inet"):
                _append_conn(conn)
        except psutil.AccessDenied:
            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    p_info = proc.info
                    pname = p_info.get("name") or ""
                    cmd = " ".join((p_info.get("cmdline") or [])[:6])
                    for conn in proc.net_connections(kind="inet"):
                        _append_conn(conn, proc_name=pname, cmdline=cmd, pid_override=p_info.get("pid"))
                except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
                    continue

        records.sort(key=lambda r: (r["port"], r["protocol"], r["pid"] or 0))
        return records

    @classmethod
    def get_system_snapshot(cls) -> dict[str, Any]:
        """获取 CPU / 内存 / 磁盘 / 网络 I/O 快照。"""
        vm = psutil.virtual_memory()
        disk = psutil.disk_usage(os.path.abspath(os.sep))
        net = psutil.net_io_counters()
        cpu_pct = psutil.cpu_percent(interval=0.05)
        boot_dt = datetime.fromtimestamp(psutil.boot_time()).strftime("%Y-%m-%d %H:%M:%S")
        return {
            "cpu_percent": round(float(cpu_pct), 1),
            "cpu_count_logical": psutil.cpu_count(logical=True) or 0,
            "memory_total_gb": round(vm.total / (1024 ** 3), 2),
            "memory_used_gb": round(vm.used / (1024 ** 3), 2),
            "memory_percent": round(float(vm.percent), 1),
            "disk_total_gb": round(disk.total / (1024 ** 3), 2),
            "disk_used_gb": round(disk.used / (1024 ** 3), 2),
            "disk_percent": round(float(disk.percent), 1),
            "net_sent_mb": round(net.bytes_sent / (1024 ** 2), 2),
            "net_recv_mb": round(net.bytes_recv / (1024 ** 2), 2),
            "boot_time": boot_dt,
        }

    @classmethod
    def terminate_process(cls, pid: int, force: bool = False) -> tuple[bool, str]:
        """安全结束指定进程（拒绝终止系统 PID <= 1 或自身进程）。"""
        if pid is None or int(pid) <= 1 or int(pid) == os.getpid():
            return False, f"拒绝终止受保护进程 PID={pid}"
        try:
            proc = psutil.Process(int(pid))
            name = proc.name()
            if force:
                proc.kill()
            else:
                proc.terminate()
            return True, f"已向进程 {name} (PID={pid}) 发送{'强制' if force else ''}终止信号"
        except psutil.NoSuchProcess:
            return False, f"进程 PID={pid} 不存在或已退出"
        except psutil.AccessDenied:
            return False, f"无权限结束进程 PID={pid}（可能需要更高权限）"
        except Exception as exc:
            return False, str(exc)
