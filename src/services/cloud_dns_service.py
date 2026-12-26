# -*- coding: utf-8 -*-
"""多云 DNS 解析管理服务（零新增依赖，纯 httpx + 官方标准签名）。

支持主流域名服务商：
- Cloudflare (API Token / Global Key, REST v4)
- 阿里云 DNS / Alidns (官方 V3 ACS3-HMAC-SHA256 签名)
- 腾讯云 DNSPod (官方 TC3-HMAC-SHA256 v3 签名)
- 华为云 DNS (官方 SDK-HMAC-SHA256 签名)
- Porkbun (JSON API v3)

附加能力：
- 本地加密多账号凭据库（复用 ConfigService 机器加密存储，磁盘零明文密钥）
- 多公共 DNS 节点并发解析生效核验（223.5.5.5 / 119.29.29.29 / 1.1.1.1 / 8.8.8.8 / 9.9.9.9）
- 一键获取本机公网 IPv4 / IPv6 并执行 DDNS 更新
- 标准 RFC 1035 BIND Zone 导出与解析
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlencode, urlparse

import httpx

from services.config_service import ConfigService


PROVIDER_META: dict[str, dict[str, Any]] = {
    "cloudflare": {
        "label": "Cloudflare",
        "fields": [
            ("api_token", "API Token（推荐，需 Zone:Read + DNS:Edit）", True),
            ("email", "账号邮箱（可选，仅用 Global API Key 时填写）", False),
            ("api_key", "Global API Key（可选，留空则使用 API Token）", True),
        ],
        "supports_proxied": True,
        "supports_line": False,
    },
    "alidns": {
        "label": "阿里云 DNS (Alidns)",
        "fields": [
            ("access_key_id", "AccessKey ID", False),
            ("access_key_secret", "AccessKey Secret", True),
        ],
        "supports_proxied": False,
        "supports_line": True,
    },
    "dnspod": {
        "label": "腾讯云 DNSPod",
        "fields": [
            ("secret_id", "SecretId", False),
            ("secret_key", "SecretKey", True),
        ],
        "supports_proxied": False,
        "supports_line": True,
    },
    "huaweicloud": {
        "label": "华为云 DNS",
        "fields": [
            ("access_key", "Access Key (AK)", False),
            ("secret_key", "Secret Key (SK)", True),
            ("endpoint", "API Endpoint（默认 https://dns.myhuaweicloud.com）", False),
        ],
        "supports_proxied": False,
        "supports_line": False,
    },
    "porkbun": {
        "label": "Porkbun",
        "fields": [
            ("api_key", "API Key (pk1_...)", False),
            ("secret_key", "Secret API Key (sk1_...)", True),
        ],
        "supports_proxied": False,
        "supports_line": False,
    },
}

PUBLIC_DNS_RESOLVERS: list[tuple[str, str]] = [
    ("阿里 DNS", "223.5.5.5"),
    ("腾讯 DNSPod", "119.29.29.29"),
    ("Cloudflare", "1.1.1.1"),
    ("Google DNS", "8.8.8.8"),
    ("Quad9", "9.9.9.9"),
]

SUPPORTED_RECORD_TYPES = ["A", "AAAA", "CNAME", "TXT", "MX", "NS", "SRV", "CAA"]


def _rfc3986_quote(val: str) -> str:
    return quote(str(val), safe="-_.~")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _to_rr(full_name: str, zone_name: str) -> str:
    """将完整域名转为相对主机记录（根域返回 @）。"""
    fqdn = full_name.strip().rstrip(".").lower()
    zone = zone_name.strip().rstrip(".").lower()
    if not fqdn or fqdn == "@" or fqdn == zone:
        return "@"
    suffix = f".{zone}"
    if fqdn.endswith(suffix):
        return fqdn[: -len(suffix)] or "@"
    return fqdn


def _to_fqdn(rr: str, zone_name: str) -> str:
    """将相对主机记录转为完整域名（不含末尾点）。"""
    host = rr.strip().rstrip(".")
    zone = zone_name.strip().rstrip(".")
    if not host or host == "@":
        return zone
    if host.lower() == zone.lower() or host.lower().endswith(f".{zone.lower()}"):
        return host
    return f"{host}.{zone}"


class CloudDnsService:
    """统一多云 DNS 解析管理与生效核验服务。"""

    def __init__(self, config_service: Optional[ConfigService] = None, store_path: Optional[Path] = None) -> None:
        self.config_service = config_service
        base = config_service.get_data_dir() if config_service else Path.cwd()
        self.store_path = Path(store_path) if store_path else (Path(base) / "cloud_dns_accounts.dat")
        self._lock = threading.RLock()
        self._accounts: list[dict[str, Any]] = self._load_accounts()

    # ── 加密账号凭据库 ──

    def _get_crypto(self) -> tuple[str, bytes]:
        if self.config_service is not None:
            return self.config_service._secret_key, self.config_service._get_write_salt()
        secret = ConfigService._derive_secret_key()
        with ConfigService._CACHE_LOCK:
            salt = ConfigService._DEFAULT_SALT_CACHE.get(secret)
            if salt is None:
                salt = os.urandom(16)
                ConfigService._DEFAULT_SALT_CACHE[secret] = salt
        return secret, salt

    def _load_accounts(self) -> list[dict[str, Any]]:
        if not self.store_path.is_file():
            return []
        try:
            text = self.store_path.read_text(encoding="utf-8").strip()
            if not text:
                return []
            if text.startswith("[") or text.startswith("{"):
                parsed = json.loads(text)
            else:
                raw = base64.urlsafe_b64decode(text)
                secret, _ = self._get_crypto()
                salt, token = raw[:16], raw[16:]
                fernet = ConfigService._get_fernet(secret, salt)
                parsed = json.loads(fernet.decrypt(token).decode("utf-8"))
            if isinstance(parsed, list):
                return parsed
            if isinstance(parsed, dict) and isinstance(parsed.get("accounts"), list):
                return parsed["accounts"]
        except Exception:
            pass
        return []

    def _save_accounts(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"accounts": self._accounts}, ensure_ascii=False, indent=2).encode("utf-8")
        secret, salt = self._get_crypto()
        fernet = ConfigService._get_fernet(secret, salt)
        encrypted = base64.urlsafe_b64encode(salt + fernet.encrypt(payload)).decode()
        tmp = self.store_path.with_name(f"{self.store_path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        tmp.write_text(encrypted, encoding="utf-8")
        os.replace(tmp, self.store_path)

    def list_accounts(self, *, mask_secrets: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for acc in self._accounts:
                item = {
                    "id": acc["id"],
                    "name": acc["name"],
                    "provider": acc["provider"],
                    "provider_label": PROVIDER_META.get(acc["provider"], {}).get("label", acc["provider"]),
                    "notes": acc.get("notes", ""),
                    "created_at": acc.get("created_at", ""),
                    "credentials": dict(acc.get("credentials") or {}),
                }
                if mask_secrets:
                    masked: dict[str, str] = {}
                    for k, v in item["credentials"].items():
                        sv = str(v or "")
                        masked[k] = (sv[:4] + "****" + sv[-3:]) if len(sv) > 10 else ("****" if sv else "")
                    item["credentials"] = masked
                out.append(item)
            return out

    def get_account(self, account_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            for acc in self._accounts:
                if acc.get("id") == account_id:
                    return {**acc, "credentials": dict(acc.get("credentials") or {})}
        return None

    def save_account(
        self,
        *,
        provider: str,
        name: str,
        credentials: dict[str, str],
        notes: str = "",
        account_id: str = "",
    ) -> dict[str, Any]:
        prov = provider.lower().strip()
        if prov not in PROVIDER_META:
            raise ValueError(f"不支持的服务商: {provider}")
        clean_creds = {k: str(v or "").strip() for k, v in (credentials or {}).items() if str(v or "").strip()}
        if not clean_creds:
            raise ValueError("请填写至少一项 API 凭据")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            aid = account_id.strip() or uuid.uuid4().hex[:10]
            record = {
                "id": aid,
                "name": name.strip() or f"{PROVIDER_META[prov]['label']} 账号",
                "provider": prov,
                "credentials": clean_creds,
                "notes": notes.strip(),
                "created_at": now,
            }
            for i, acc in enumerate(self._accounts):
                if acc.get("id") == aid:
                    record["created_at"] = acc.get("created_at") or now
                    self._accounts[i] = record
                    self._save_accounts()
                    return dict(record)
            self._accounts.insert(0, record)
            self._save_accounts()
            return dict(record)

    def delete_account(self, account_id: str) -> bool:
        with self._lock:
            before = len(self._accounts)
            self._accounts = [a for a in self._accounts if a.get("id") != account_id]
            if len(self._accounts) < before:
                self._save_accounts()
                return True
            return False

    # ── 官方签名工具方法（纯标准库，可独立单元测试） ──

    @staticmethod
    def sign_alidns_v3(
        access_key_id: str,
        access_key_secret: str,
        action: str,
        params: dict[str, Any],
        *,
        host: str = "alidns.aliyuncs.com",
        version: str = "2015-01-09",
        now_utc: Optional[datetime] = None,
        nonce: Optional[str] = None,
    ) -> tuple[str, dict[str, str]]:
        """阿里云 V3 ACS3-HMAC-SHA256 签名，返回 (url, headers)。"""
        dt = now_utc or datetime.now(timezone.utc)
        acs_date = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        sig_nonce = nonce or uuid.uuid4().hex
        body_hash = _sha256_hex(b"")

        sorted_params = sorted((str(k), str(v)) for k, v in params.items() if v is not None and v != "")
        canonical_query = "&".join(f"{_rfc3986_quote(k)}={_rfc3986_quote(v)}" for k, v in sorted_params)

        sign_headers = {
            "host": host,
            "x-acs-action": action,
            "x-acs-content-sha256": body_hash,
            "x-acs-date": acs_date,
            "x-acs-signature-nonce": sig_nonce,
            "x-acs-version": version,
        }
        sorted_hkeys = sorted(sign_headers.keys())
        canonical_headers = "".join(f"{k}:{sign_headers[k].strip()}\n" for k in sorted_hkeys)
        signed_headers = ";".join(sorted_hkeys)

        canonical_request = (
            f"GET\n/\n{canonical_query}\n{canonical_headers}\n{signed_headers}\n{body_hash}"
        )
        string_to_sign = f"ACS3-HMAC-SHA256\n{_sha256_hex(canonical_request.encode('utf-8'))}"
        signature = hmac.new(
            access_key_secret.encode("utf-8"),
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        headers = {
            "Host": host,
            "x-acs-action": action,
            "x-acs-version": version,
            "x-acs-date": acs_date,
            "x-acs-signature-nonce": sig_nonce,
            "x-acs-content-sha256": body_hash,
            "Authorization": f"ACS3-HMAC-SHA256 Credential={access_key_id},SignedHeaders={signed_headers},Signature={signature}",
        }
        url = f"https://{host}/" + (f"?{canonical_query}" if canonical_query else "")
        return url, headers

    @staticmethod
    def sign_tencent_tc3(
        secret_id: str,
        secret_key: str,
        action: str,
        payload_dict: dict[str, Any],
        *,
        service: str = "dnspod",
        host: str = "dnspod.tencentcloudapi.com",
        version: str = "2021-03-23",
        timestamp: Optional[int] = None,
    ) -> tuple[str, dict[str, str], bytes]:
        """腾讯云 TC3-HMAC-SHA256 v3 签名，返回 (url, headers, payload_bytes)。"""
        ts = int(timestamp if timestamp is not None else time.time())
        date_str = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
        payload_bytes = json.dumps(payload_dict, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        content_type = "application/json; charset=utf-8"

        canonical_headers = (
            f"content-type:{content_type}\n"
            f"host:{host}\n"
            f"x-tc-action:{action.lower()}\n"
        )
        signed_headers = "content-type;host;x-tc-action"
        canonical_request = (
            f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{_sha256_hex(payload_bytes)}"
        )
        credential_scope = f"{date_str}/{service}/tc3_request"
        string_to_sign = (
            f"TC3-HMAC-SHA256\n{ts}\n{credential_scope}\n{_sha256_hex(canonical_request.encode('utf-8'))}"
        )
        secret_date = _hmac_sha256(f"TC3{secret_key}".encode("utf-8"), date_str)
        secret_service = _hmac_sha256(secret_date, service)
        secret_signing = _hmac_sha256(secret_service, "tc3_request")
        signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        headers = {
            "Host": host,
            "Content-Type": content_type,
            "X-TC-Action": action,
            "X-TC-Version": version,
            "X-TC-Timestamp": str(ts),
            "Authorization": (
                f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
                f"SignedHeaders={signed_headers}, Signature={signature}"
            ),
        }
        return f"https://{host}/", headers, payload_bytes

    @staticmethod
    def sign_huawei_sdk(
        access_key: str,
        secret_key: str,
        method: str,
        url: str,
        *,
        body: bytes = b"",
        now_utc: Optional[datetime] = None,
    ) -> dict[str, str]:
        """华为云官方 SDK-HMAC-SHA256 签名，返回请求头字典。"""
        dt = now_utc or datetime.now(timezone.utc)
        sdk_date = dt.strftime("%Y%m%dT%H%M%SZ")
        parsed = urlparse(url)
        host = parsed.netloc
        path = parsed.path or "/"
        canonical_uri = path if path.endswith("/") else f"{path}/"

        # 解析并排序查询参数
        query_pairs: list[tuple[str, str]] = []
        if parsed.query:
            for pair in parsed.query.split("&"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    query_pairs.append((k, v))
                elif pair:
                    query_pairs.append((pair, ""))
        query_pairs.sort()
        canonical_query = "&".join(f"{k}={v}" for k, v in query_pairs)

        headers_to_sign = {
            "host": host,
            "x-sdk-date": sdk_date,
        }
        if body:
            headers_to_sign["content-type"] = "application/json"
        sorted_hkeys = sorted(headers_to_sign.keys())
        canonical_headers = "".join(f"{k}:{headers_to_sign[k].strip()}\n" for k in sorted_hkeys)
        signed_headers = ";".join(sorted_hkeys)
        body_hash = _sha256_hex(body)

        canonical_request = (
            f"{method.upper()}\n{canonical_uri}\n{canonical_query}\n"
            f"{canonical_headers}\n{signed_headers}\n{body_hash}"
        )
        string_to_sign = f"SDK-HMAC-SHA256\n{sdk_date}\n{_sha256_hex(canonical_request.encode('utf-8'))}"
        signature = hmac.new(
            secret_key.encode("utf-8"),
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        out_headers = {
            "Host": host,
            "X-Sdk-Date": sdk_date,
            "Authorization": f"SDK-HMAC-SHA256 Access={access_key}, SignedHeaders={signed_headers}, Signature={signature}",
        }
        if body:
            out_headers["Content-Type"] = "application/json"
        return out_headers

    # ── 统一多云操作接口（list_zones / list_records / create / update / delete） ──

    def _resolve_account(self, account_or_id: dict[str, Any] | str) -> dict[str, Any]:
        if isinstance(account_or_id, str):
            acc = self.get_account(account_or_id)
            if not acc:
                raise ValueError(f"未找到账号 ID: {account_or_id}")
            return acc
        return account_or_id

    @staticmethod
    def _cf_headers(creds: dict[str, str]) -> dict[str, str]:
        token = creds.get("api_token", "").strip()
        if token:
            return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        email = creds.get("email", "").strip()
        key = creds.get("api_key", "").strip()
        if email and key:
            return {"X-Auth-Email": email, "X-Auth-Key": key, "Content-Type": "application/json"}
        raise ValueError("Cloudflare 需填写 API Token（或邮箱 + Global API Key）")

    def list_zones(self, account_or_id: dict[str, Any] | str, *, timeout: float = 12.0) -> list[dict[str, Any]]:
        """拉取账号下的域名列表，统一返回 [{id, name, status, provider}]。"""
        acc = self._resolve_account(account_or_id)
        prov = acc["provider"]
        creds = acc.get("credentials") or {}

        with httpx.Client(timeout=timeout) as client:
            if prov == "cloudflare":
                r = client.get("https://api.cloudflare.com/client/v4/zones?per_page=50", headers=self._cf_headers(creds))
                data = r.json()
                if not data.get("success"):
                    errs = "; ".join(e.get("message", "") for e in (data.get("errors") or []))
                    raise RuntimeError(f"Cloudflare API 错误: {errs or r.text[:200]}")
                return [
                    {"id": z["id"], "name": z["name"], "status": z.get("status", "active"), "provider": prov}
                    for z in (data.get("result") or [])
                ]

            if prov == "alidns":
                ak, sk = creds.get("access_key_id", ""), creds.get("access_key_secret", "")
                if not ak or not sk:
                    raise ValueError("阿里云 DNS 需填写 AccessKey ID 与 AccessKey Secret")
                url, headers = self.sign_alidns_v3(ak, sk, "DescribeDomains", {"PageSize": 100})
                r = client.get(url, headers=headers)
                data = r.json()
                if r.status_code >= 400 or data.get("Code"):
                    raise RuntimeError(f"阿里云 DNS 错误: {data.get('Message') or data.get('Code') or r.text[:200]}")
                domains = (data.get("Domains") or {}).get("Domain") or []
                return [
                    {"id": d["DomainName"], "name": d["DomainName"], "status": d.get("RecordCount", ""), "provider": prov}
                    for d in domains
                ]

            if prov == "dnspod":
                sid, skey = creds.get("secret_id", ""), creds.get("secret_key", "")
                if not sid or not skey:
                    raise ValueError("腾讯云 DNSPod 需填写 SecretId 与 SecretKey")
                url, headers, body = self.sign_tencent_tc3(sid, skey, "DescribeDomainList", {"Limit": 100})
                r = client.post(url, headers=headers, content=body)
                resp = (r.json() or {}).get("Response") or {}
                if resp.get("Error"):
                    raise RuntimeError(f"DNSPod 错误: {resp['Error'].get('Message') or resp['Error'].get('Code')}")
                return [
                    {"id": str(d.get("DomainId", d["Name"])), "name": d["Name"], "status": d.get("Status", ""), "provider": prov}
                    for d in (resp.get("DomainList") or [])
                ]

            if prov == "huaweicloud":
                ak, sk = creds.get("access_key", ""), creds.get("secret_key", "")
                if not ak or not sk:
                    raise ValueError("华为云 DNS 需填写 AK 与 SK")
                ep = (creds.get("endpoint") or "https://dns.myhuaweicloud.com").rstrip("/")
                if urlparse(ep).scheme.lower() != "https":
                    raise ValueError("华为云 DNS Endpoint 必须使用 https:// 协议")
                url = f"{ep}/v2/zones?limit=100"
                headers = self.sign_huawei_sdk(ak, sk, "GET", url)
                r = client.get(url, headers=headers)
                data = r.json()
                if r.status_code >= 400:
                    raise RuntimeError(f"华为云 DNS 错误: {data.get('message') or data.get('error_msg') or r.text[:200]}")
                return [
                    {"id": z["id"], "name": z["name"].rstrip("."), "status": z.get("status", ""), "provider": prov}
                    for z in (data.get("zones") or [])
                ]

            if prov == "porkbun":
                ak, sk = creds.get("api_key", ""), creds.get("secret_key", "")
                if not ak or not sk:
                    raise ValueError("Porkbun 需填写 API Key 与 Secret API Key")
                r = client.post(
                    "https://api.porkbun.com/api/json/v3/domain/listAll",
                    json={"apikey": ak, "secretapikey": sk},
                )
                data = r.json()
                if data.get("status") != "SUCCESS":
                    raise RuntimeError(f"Porkbun 错误: {data.get('message') or r.text[:200]}")
                return [
                    {"id": d["domain"], "name": d["domain"], "status": d.get("status", ""), "provider": prov}
                    for d in (data.get("domains") or [])
                ]

        raise ValueError(f"不支持的服务商: {prov}")

    def list_records(
        self,
        account_or_id: dict[str, Any] | str,
        zone_id: str,
        zone_name: str,
        *,
        timeout: float = 12.0,
    ) -> list[dict[str, Any]]:
        """拉取指定域名的全部 DNS 解析记录，统一标准化字段。"""
        acc = self._resolve_account(account_or_id)
        prov = acc["provider"]
        creds = acc.get("credentials") or {}

        with httpx.Client(timeout=timeout) as client:
            if prov == "cloudflare":
                r = client.get(
                    f"https://api.cloudflare.com/client/v4/zones/{quote(str(zone_id), safe='')}/dns_records?per_page=100",
                    headers=self._cf_headers(creds),
                )
                data = r.json()
                if not data.get("success"):
                    errs = "; ".join(e.get("message", "") for e in (data.get("errors") or []))
                    raise RuntimeError(f"Cloudflare 错误: {errs or r.text[:200]}")
                return [
                    {
                        "id": str(rec["id"]),
                        "rr": _to_rr(rec.get("name", ""), zone_name),
                        "fqdn": rec.get("name", "").rstrip("."),
                        "type": str(rec.get("type", "")).upper(),
                        "value": str(rec.get("content", "")),
                        "ttl": int(rec.get("ttl") or 1),
                        "proxied": bool(rec.get("proxied", False)),
                        "priority": rec.get("priority"),
                        "line": "",
                        "status": "ENABLE",
                    }
                    for rec in (data.get("result") or [])
                ]

            if prov == "alidns":
                ak, sk = creds.get("access_key_id", ""), creds.get("access_key_secret", "")
                url, headers = self.sign_alidns_v3(
                    ak, sk, "DescribeDomainRecords", {"DomainName": zone_name, "PageSize": 500}
                )
                r = client.get(url, headers=headers)
                data = r.json()
                if r.status_code >= 400 or data.get("Code"):
                    raise RuntimeError(f"阿里云 DNS 错误: {data.get('Message') or data.get('Code')}")
                recs = (data.get("DomainRecords") or {}).get("Record") or []
                return [
                    {
                        "id": str(rec["RecordId"]),
                        "rr": rec.get("RR", "@"),
                        "fqdn": _to_fqdn(rec.get("RR", "@"), zone_name),
                        "type": str(rec.get("Type", "")).upper(),
                        "value": str(rec.get("Value", "")),
                        "ttl": int(rec.get("TTL") or 600),
                        "proxied": False,
                        "priority": rec.get("Priority"),
                        "line": rec.get("Line", "default"),
                        "status": rec.get("Status", "ENABLE"),
                    }
                    for rec in recs
                ]

            if prov == "dnspod":
                sid, skey = creds.get("secret_id", ""), creds.get("secret_key", "")
                url, headers, body = self.sign_tencent_tc3(
                    sid, skey, "DescribeRecordList", {"Domain": zone_name, "Limit": 500}
                )
                r = client.post(url, headers=headers, content=body)
                resp = (r.json() or {}).get("Response") or {}
                if resp.get("Error"):
                    raise RuntimeError(f"DNSPod 错误: {resp['Error'].get('Message') or resp['Error'].get('Code')}")
                return [
                    {
                        "id": str(rec["RecordId"]),
                        "rr": rec.get("Name", "@"),
                        "fqdn": _to_fqdn(rec.get("Name", "@"), zone_name),
                        "type": str(rec.get("Type", "")).upper(),
                        "value": str(rec.get("Value", "")),
                        "ttl": int(rec.get("TTL") or 600),
                        "proxied": False,
                        "priority": rec.get("MX") or None,
                        "line": rec.get("Line", "默认"),
                        "status": rec.get("Status", "ENABLE"),
                    }
                    for rec in (resp.get("RecordList") or [])
                ]

            if prov == "huaweicloud":
                ak, sk = creds.get("access_key", ""), creds.get("secret_key", "")
                ep = (creds.get("endpoint") or "https://dns.myhuaweicloud.com").rstrip("/")
                if urlparse(ep).scheme.lower() != "https":
                    raise ValueError("华为云 DNS Endpoint 必须使用 https:// 协议")
                url = f"{ep}/v2/zones/{quote(str(zone_id), safe='')}/recordsets?limit=500"
                headers = self.sign_huawei_sdk(ak, sk, "GET", url)
                r = client.get(url, headers=headers)
                data = r.json()
                if r.status_code >= 400:
                    raise RuntimeError(f"华为云 DNS 错误: {data.get('message') or data.get('error_msg') or r.text[:200]}")
                return [
                    {
                        "id": str(rec["id"]),
                        "rr": _to_rr(rec.get("name", ""), zone_name),
                        "fqdn": rec.get("name", "").rstrip("."),
                        "type": str(rec.get("type", "")).upper(),
                        "value": ", ".join(rec.get("records") or []),
                        "ttl": int(rec.get("ttl") or 300),
                        "proxied": False,
                        "priority": None,
                        "line": "",
                        "status": rec.get("status", "ACTIVE"),
                    }
                    for rec in (data.get("recordsets") or [])
                ]

            if prov == "porkbun":
                ak, sk = creds.get("api_key", ""), creds.get("secret_key", "")
                r = client.post(
                    f"https://api.porkbun.com/api/json/v3/dns/retrieve/{quote(str(zone_name), safe='')}",
                    json={"apikey": ak, "secretapikey": sk},
                )
                data = r.json()
                if data.get("status") != "SUCCESS":
                    raise RuntimeError(f"Porkbun 错误: {data.get('message') or r.text[:200]}")
                return [
                    {
                        "id": str(rec["id"]),
                        "rr": _to_rr(rec.get("name", ""), zone_name),
                        "fqdn": rec.get("name", "").rstrip("."),
                        "type": str(rec.get("type", "")).upper(),
                        "value": str(rec.get("content", "")),
                        "ttl": int(rec.get("ttl") or 600),
                        "proxied": False,
                        "priority": int(rec["prio"]) if str(rec.get("prio", "")).isdigit() else None,
                        "line": "",
                        "status": "ENABLE",
                    }
                    for rec in (data.get("records") or [])
                ]

        raise ValueError(f"不支持的服务商: {prov}")

    def upsert_record(
        self,
        account_or_id: dict[str, Any] | str,
        zone_id: str,
        zone_name: str,
        *,
        rr: str,
        rtype: str,
        value: str,
        ttl: int = 600,
        proxied: bool = False,
        priority: Optional[int] = None,
        line: str = "",
        record_id: str = "",
        timeout: float = 12.0,
    ) -> dict[str, Any]:
        """创建或更新一条 DNS 解析记录（record_id 为空则新建，否则更新）。"""
        acc = self._resolve_account(account_or_id)
        prov = acc["provider"]
        creds = acc.get("credentials") or {}
        rr_clean = rr.strip() or "@"
        rtype_clean = rtype.strip().upper()
        val_clean = value.strip()
        if not val_clean:
            raise ValueError("记录值不能为空")
        fqdn = _to_fqdn(rr_clean, zone_name)

        with httpx.Client(timeout=timeout) as client:
            if prov == "cloudflare":
                payload: dict[str, Any] = {
                    "type": rtype_clean,
                    "name": fqdn,
                    "content": val_clean,
                    "ttl": 1 if proxied else max(60, int(ttl or 600)),
                    "proxied": bool(proxied) if rtype_clean in ("A", "AAAA", "CNAME") else False,
                }
                if rtype_clean == "MX" and priority is not None:
                    payload["priority"] = int(priority)
                qz = quote(str(zone_id), safe="")
                if record_id:
                    qr = quote(str(record_id), safe="")
                    r = client.put(
                        f"https://api.cloudflare.com/client/v4/zones/{qz}/dns_records/{qr}",
                        headers=self._cf_headers(creds),
                        json=payload,
                    )
                else:
                    r = client.post(
                        f"https://api.cloudflare.com/client/v4/zones/{qz}/dns_records",
                        headers=self._cf_headers(creds),
                        json=payload,
                    )
                data = r.json()
                if not data.get("success"):
                    errs = "; ".join(e.get("message", "") for e in (data.get("errors") or []))
                    raise RuntimeError(f"Cloudflare 操作失败: {errs or r.text[:200]}")
                res = data.get("result") or {}
                return {"id": str(res.get("id", record_id)), "fqdn": fqdn, "type": rtype_clean, "value": val_clean}

            if prov == "alidns":
                ak, sk = creds.get("access_key_id", ""), creds.get("access_key_secret", "")
                params: dict[str, Any] = {
                    "RR": rr_clean,
                    "Type": rtype_clean,
                    "Value": val_clean,
                    "TTL": max(600, int(ttl or 600)),
                }
                if line:
                    params["Line"] = line
                if rtype_clean == "MX":
                    params["Priority"] = int(priority if priority is not None else 10)
                if record_id:
                    action = "UpdateDomainRecord"
                    params["RecordId"] = record_id
                else:
                    action = "AddDomainRecord"
                    params["DomainName"] = zone_name
                url, headers = self.sign_alidns_v3(ak, sk, action, params)
                r = client.get(url, headers=headers)
                data = r.json()
                if r.status_code >= 400 or data.get("Code"):
                    raise RuntimeError(f"阿里云 DNS 操作失败: {data.get('Message') or data.get('Code')}")
                return {"id": str(data.get("RecordId", record_id)), "fqdn": fqdn, "type": rtype_clean, "value": val_clean}

            if prov == "dnspod":
                sid, skey = creds.get("secret_id", ""), creds.get("secret_key", "")
                payload = {
                    "Domain": zone_name,
                    "SubDomain": rr_clean,
                    "RecordType": rtype_clean,
                    "RecordLine": line or "默认",
                    "Value": val_clean,
                    "TTL": max(600, int(ttl or 600)),
                }
                if rtype_clean == "MX":
                    payload["MX"] = int(priority if priority is not None else 10)
                if record_id:
                    action = "ModifyRecord"
                    payload["RecordId"] = int(record_id)
                else:
                    action = "CreateRecord"
                url, headers, body = self.sign_tencent_tc3(sid, skey, action, payload)
                r = client.post(url, headers=headers, content=body)
                resp = (r.json() or {}).get("Response") or {}
                if resp.get("Error"):
                    raise RuntimeError(f"DNSPod 操作失败: {resp['Error'].get('Message') or resp['Error'].get('Code')}")
                return {"id": str(resp.get("RecordId", record_id)), "fqdn": fqdn, "type": rtype_clean, "value": val_clean}

            if prov == "huaweicloud":
                ak, sk = creds.get("access_key", ""), creds.get("secret_key", "")
                ep = (creds.get("endpoint") or "https://dns.myhuaweicloud.com").rstrip("/")
                if urlparse(ep).scheme.lower() != "https":
                    raise ValueError("华为云 DNS Endpoint 必须使用 https:// 协议")
                qz = quote(str(zone_id), safe="")
                rec_val = val_clean
                if rtype_clean == "TXT" and not (rec_val.startswith('"') and rec_val.endswith('"')):
                    rec_val = f'"{rec_val}"'
                body = json.dumps(
                    {
                        "name": f"{fqdn}.",
                        "type": rtype_clean,
                        "records": [rec_val],
                        "ttl": max(1, int(ttl or 300)),
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                if record_id:
                    qr = quote(str(record_id), safe="")
                    url = f"{ep}/v2/zones/{qz}/recordsets/{qr}"
                    headers = self.sign_huawei_sdk(ak, sk, "PUT", url, body=body)
                    r = client.put(url, headers=headers, content=body)
                else:
                    url = f"{ep}/v2/zones/{qz}/recordsets"
                    headers = self.sign_huawei_sdk(ak, sk, "POST", url, body=body)
                    r = client.post(url, headers=headers, content=body)
                data = r.json()
                if r.status_code >= 400:
                    raise RuntimeError(f"华为云 DNS 操作失败: {data.get('message') or data.get('error_msg') or r.text[:200]}")
                return {"id": str(data.get("id", record_id)), "fqdn": fqdn, "type": rtype_clean, "value": val_clean}

            if prov == "porkbun":
                ak, sk = creds.get("api_key", ""), creds.get("secret_key", "")
                payload = {
                    "apikey": ak,
                    "secretapikey": sk,
                    "name": "" if rr_clean == "@" else rr_clean,
                    "type": rtype_clean,
                    "content": val_clean,
                    "ttl": str(max(600, int(ttl or 600))),
                }
                if rtype_clean == "MX" and priority is not None:
                    payload["prio"] = str(int(priority))
                qzn = quote(str(zone_name), safe="")
                url = (
                    f"https://api.porkbun.com/api/json/v3/dns/edit/{qzn}/{quote(str(record_id), safe='')}"
                    if record_id
                    else f"https://api.porkbun.com/api/json/v3/dns/create/{qzn}"
                )
                r = client.post(url, json=payload)
                data = r.json()
                if data.get("status") != "SUCCESS":
                    raise RuntimeError(f"Porkbun 操作失败: {data.get('message') or r.text[:200]}")
                return {"id": str(data.get("id", record_id)), "fqdn": fqdn, "type": rtype_clean, "value": val_clean}

        raise ValueError(f"不支持的服务商: {prov}")

    def delete_record(
        self,
        account_or_id: dict[str, Any] | str,
        zone_id: str,
        zone_name: str,
        record_id: str,
        *,
        timeout: float = 12.0,
    ) -> bool:
        """删除一条 DNS 解析记录。"""
        acc = self._resolve_account(account_or_id)
        prov = acc["provider"]
        creds = acc.get("credentials") or {}

        with httpx.Client(timeout=timeout) as client:
            if prov == "cloudflare":
                r = client.delete(
                    f"https://api.cloudflare.com/client/v4/zones/{quote(str(zone_id), safe='')}/dns_records/{quote(str(record_id), safe='')}",
                    headers=self._cf_headers(creds),
                )
                data = r.json()
                if not data.get("success"):
                    errs = "; ".join(e.get("message", "") for e in (data.get("errors") or []))
                    raise RuntimeError(f"Cloudflare 删除失败: {errs or r.text[:200]}")
                return True

            if prov == "alidns":
                ak, sk = creds.get("access_key_id", ""), creds.get("access_key_secret", "")
                url, headers = self.sign_alidns_v3(ak, sk, "DeleteDomainRecord", {"RecordId": record_id})
                r = client.get(url, headers=headers)
                data = r.json()
                if r.status_code >= 400 or data.get("Code"):
                    raise RuntimeError(f"阿里云 DNS 删除失败: {data.get('Message') or data.get('Code')}")
                return True

            if prov == "dnspod":
                sid, skey = creds.get("secret_id", ""), creds.get("secret_key", "")
                url, headers, body = self.sign_tencent_tc3(
                    sid, skey, "DeleteRecord", {"Domain": zone_name, "RecordId": int(record_id)}
                )
                r = client.post(url, headers=headers, content=body)
                resp = (r.json() or {}).get("Response") or {}
                if resp.get("Error"):
                    raise RuntimeError(f"DNSPod 删除失败: {resp['Error'].get('Message') or resp['Error'].get('Code')}")
                return True

            if prov == "huaweicloud":
                ak, sk = creds.get("access_key", ""), creds.get("secret_key", "")
                ep = (creds.get("endpoint") or "https://dns.myhuaweicloud.com").rstrip("/")
                if urlparse(ep).scheme.lower() != "https":
                    raise ValueError("华为云 DNS Endpoint 必须使用 https:// 协议")
                url = f"{ep}/v2/zones/{quote(str(zone_id), safe='')}/recordsets/{quote(str(record_id), safe='')}"
                headers = self.sign_huawei_sdk(ak, sk, "DELETE", url)
                r = client.delete(url, headers=headers)
                if r.status_code >= 400:
                    raise RuntimeError(f"华为云 DNS 删除失败: {r.text[:200]}")
                return True

            if prov == "porkbun":
                ak, sk = creds.get("api_key", ""), creds.get("secret_key", "")
                r = client.post(
                    f"https://api.porkbun.com/api/json/v3/dns/delete/{quote(str(zone_name), safe='')}/{quote(str(record_id), safe='')}",
                    json={"apikey": ak, "secretapikey": sk},
                )
                data = r.json()
                if data.get("status") != "SUCCESS":
                    raise RuntimeError(f"Porkbun 删除失败: {data.get('message') or r.text[:200]}")
                return True

        raise ValueError(f"不支持的服务商: {prov}")

    # ── 多节点 DNS 生效核验 & 公网 IP DDNS & BIND Zone 导入导出 ──

    @staticmethod
    def verify_propagation(
        fqdn: str,
        rtype: str = "A",
        expected_value: str = "",
        timeout: float = 3.0,
    ) -> list[dict[str, Any]]:
        """向国内/海外 5 大公共 DNS 节点并发核验记录是否生效。"""
        import dns.resolver

        target = fqdn.strip().rstrip(".")
        qtype = rtype.strip().upper() or "A"
        expected = expected_value.strip().strip('"').rstrip(".").lower()

        def _query_one(label: str, server_ip: str) -> dict[str, Any]:
            resolver = dns.resolver.Resolver(configure=False)
            resolver.nameservers = [server_ip]
            resolver.lifetime = timeout
            resolver.timeout = timeout
            t0 = time.perf_counter()
            try:
                ans = resolver.resolve(target, qtype)
                ms = round((time.perf_counter() - t0) * 1000, 1)
                values = [str(r.to_text()).strip() for r in ans]
                norm_vals = [v.strip('"').rstrip(".").lower() for v in values]
                matched = (not expected) or any(nv == expected for nv in norm_vals)
                return {
                    "label": label,
                    "server": server_ip,
                    "ok": True,
                    "matched": matched,
                    "values": values,
                    "latency_ms": ms,
                    "error": "",
                }
            except Exception as ex:
                ms = round((time.perf_counter() - t0) * 1000, 1)
                return {
                    "label": label,
                    "server": server_ip,
                    "ok": False,
                    "matched": False,
                    "values": [],
                    "latency_ms": ms,
                    "error": type(ex).__name__,
                }

        results: list[dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(PUBLIC_DNS_RESOLVERS)) as pool:
            futs = [pool.submit(_query_one, lbl, ip) for lbl, ip in PUBLIC_DNS_RESOLVERS]
            for fut in futs:
                results.append(fut.result())
        return results

    @staticmethod
    def get_public_ip(version: int = 4, timeout: float = 5.0) -> str:
        """获取本机公网 IPv4 或 IPv6 地址（用于一键 DDNS）。"""
        urls = (
            ["https://4.ipw.cn", "https://api.ipify.org", "https://ifconfig.me/ip"]
            if version == 4
            else ["https://6.ipw.cn", "https://api64.ipify.org"]
        )
        with httpx.Client(timeout=timeout) as client:
            for u in urls:
                try:
                    r = client.get(u)
                    if r.status_code == 200:
                        ip = r.text.strip()
                        if ip and ((version == 4 and "." in ip) or (version == 6 and ":" in ip)):
                            return ip
                except Exception:
                    continue
        raise RuntimeError(f"无法获取本机公网 IPv{version} 地址，请检查网络连接")

    @staticmethod
    def export_bind_zone(zone_name: str, records: list[dict[str, Any]]) -> str:
        """将记录列表导出为标准 RFC 1035 BIND Zone 文本。"""
        zone = zone_name.strip().rstrip(".")
        lines = [
            f"; BIND Zone Export for {zone} (Generated by MTools)",
            f"$ORIGIN {zone}.",
            "$TTL 600",
            "",
        ]
        for rec in records:
            rr = rec.get("rr") or _to_rr(rec.get("fqdn", ""), zone)
            ttl = int(rec.get("ttl") or 600)
            if ttl <= 1:
                ttl = 300
            rtype = str(rec.get("type", "A")).upper()
            val = str(rec.get("value", "")).strip()
            if rtype == "TXT" and not (val.startswith('"') and val.endswith('"')):
                val = f'"{val}"'
            elif rtype in ("CNAME", "NS") and val and not val.endswith("."):
                val = f"{val}."
            elif rtype == "MX":
                prio = rec.get("priority")
                if prio is not None and not re.match(r"^\d+\s+", val):
                    val = f"{int(prio)} {val}"
                if not val.endswith("."):
                    val = f"{val}."
            lines.append(f"{rr:<24} {ttl:<6} IN  {rtype:<6} {val}")
        return "\n".join(lines) + "\n"

    @staticmethod
    def parse_bind_zone(zone_name: str, text: str) -> list[dict[str, Any]]:
        """解析标准 BIND Zone 文本为结构化记录列表。"""
        zone = zone_name.strip().rstrip(".")
        default_ttl = 600
        records: list[dict[str, Any]] = []
        last_name = "@"

        def _strip_zone_comment(s: str) -> str:
            in_q = False
            esc = False
            for i, ch in enumerate(s):
                if esc:
                    esc = False
                    continue
                if ch == "\\":
                    esc = True
                    continue
                if ch == '"':
                    in_q = not in_q
                elif ch == ";" and not in_q:
                    return s[:i].strip()
            return s.strip()

        for raw in text.splitlines():
            line = _strip_zone_comment(raw)
            if not line:
                continue
            if line.upper().startswith("$ORIGIN"):
                parts = line.split()
                if len(parts) >= 2 and not zone:
                    zone = parts[1].rstrip(".")
                continue
            if line.upper().startswith("$TTL"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    default_ttl = int(parts[1])
                continue

            tokens = line.split()
            if len(tokens) < 3:
                continue
            idx = 0
            # 第一列：名称（省略则沿用上一行）
            if tokens[0].upper() in ("IN", *SUPPORTED_RECORD_TYPES) or tokens[0].isdigit():
                name = last_name
            else:
                name = tokens[0]
                last_name = name
                idx = 1

            ttl = default_ttl
            if idx < len(tokens) and tokens[idx].isdigit():
                ttl = int(tokens[idx])
                idx += 1
            if idx < len(tokens) and tokens[idx].upper() == "IN":
                idx += 1
            if idx < len(tokens) and tokens[idx].isdigit():
                ttl = int(tokens[idx])
                idx += 1
            if idx >= len(tokens):
                continue

            rtype = tokens[idx].upper()
            if rtype not in SUPPORTED_RECORD_TYPES:
                continue
            val_raw = " ".join(tokens[idx + 1 :]).strip()
            if not val_raw:
                continue

            priority: Optional[int] = None
            val = val_raw
            if rtype == "MX":
                m = re.match(r"^(\d+)\s+(.+)$", val_raw)
                if m:
                    priority = int(m.group(1))
                    val = m.group(2).strip().rstrip(".")
            elif rtype in ("CNAME", "NS"):
                val = val_raw.rstrip(".")
            elif rtype == "TXT" and val_raw.startswith('"') and val_raw.endswith('"') and len(val_raw) >= 2:
                val = val_raw[1:-1]

            rr = _to_rr(name, zone) if zone else name
            records.append({
                "rr": rr,
                "fqdn": _to_fqdn(rr, zone) if zone else name.rstrip("."),
                "type": rtype,
                "value": val,
                "ttl": ttl,
                "priority": priority,
                "proxied": False,
            })
        return records
