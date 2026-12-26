# -*- coding: utf-8 -*-
"""远程连接管理 (SSH / RDP / VNC) 与多云 DNS 解析管理综合测试。"""

from __future__ import annotations

import json
import socket
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from services.cloud_dns_service import CloudDnsService, PROVIDER_META
from services.remote_manager_service import RemoteManagerService


# ═══════════════════════════════════════════════════════════════════
# 1. RemoteManagerService (SSH / RDP / VNC / 隧道 / 探活)
# ═══════════════════════════════════════════════════════════════════


def test_remote_vault_encrypted_crud_and_filtering(tmp_path: Path):
    store = tmp_path / "remote_hosts.dat"
    svc = RemoteManagerService(store_path=store)

    h1 = svc.save_host({
        "name": "Prod Web",
        "protocol": "ssh",
        "group": "生产",
        "host": "10.0.0.10",
        "port": 2222,
        "username": "ubuntu",
        "password": "TopSecretPassword!999",
        "key_path": "~/.ssh/id_ed25519",
        "proxy_jump": "bastion",
        "tags": "web,linux",
    })
    h2 = svc.save_host({
        "name": "Win Server",
        "protocol": "rdp",
        "group": "生产",
        "host": "10.0.0.20",
        "username": "Administrator",
        "rdp_options": {"domain": "CORP", "fullscreen": False, "width": 1600, "height": 900, "drives": True},
    })
    h3 = svc.save_host({
        "name": "Mac Studio VNC",
        "protocol": "vnc",
        "group": "内网",
        "host": "192.168.1.50",
        "port": 5901,
        "password": "vnc@pass/word",
        "vnc_via_ssh_id": h1["id"],
    })

    # 磁盘文件必须是加密后的密文，不得包含明文密码或主机名
    raw_disk = store.read_text(encoding="utf-8")
    assert "TopSecretPassword!999" not in raw_disk
    assert "vnc@pass/word" not in raw_disk
    assert "10.0.0.10" not in raw_disk

    # 重新加载应完整还原
    reloaded = RemoteManagerService(store_path=store)
    assert len(reloaded.list_hosts()) == 3
    assert len(reloaded.list_hosts(protocol="ssh")) == 1
    assert len(reloaded.list_hosts(group="生产")) == 2
    assert len(reloaded.list_hosts(query="studio")) == 1
    assert reloaded.get_host(h1["id"])["password"] == "TopSecretPassword!999"

    # 隧道 CRUD
    t = reloaded.save_tunnel({
        "name": "MySQL 转发",
        "ssh_host_id": h1["id"],
        "mode": "local",
        "local_port": 13306,
        "remote_host": "127.0.0.1",
        "remote_port": 3306,
    })
    tunnel_cmd = reloaded.build_tunnel_command(t, reloaded.get_host(h1["id"]))
    assert "-L" in tunnel_cmd
    assert "127.0.0.1:13306:127.0.0.1:3306" in tunnel_cmd
    assert "-J" in tunnel_cmd and "bastion" in tunnel_cmd

    t_socks = reloaded.save_tunnel({
        "name": "SOCKS5",
        "ssh_host_id": h1["id"],
        "mode": "socks",
        "local_port": 10808,
    })
    socks_cmd = reloaded.build_tunnel_command(t_socks, reloaded.get_host(h1["id"]))
    assert "-D" in socks_cmd and "127.0.0.1:10808" in socks_cmd

    assert reloaded.delete_tunnel(t["id"]) is True
    assert reloaded.delete_host(h3["id"]) is True
    assert len(reloaded.list_hosts()) == 2


def test_ssh_config_parse_import_export_and_commands(tmp_path: Path):
    cfg_text = """
# Global defaults
Host *
    ServerAliveInterval 60

Host prod-api prod-worker
    HostName 203.0.113.10
    User deploy
    Port 2202
    IdentityFile ~/.ssh/prod_ed25519
    ProxyJump jumpbox
    ForwardAgent yes

Host staging
    HostName 198.51.100.8
    User root
"""
    cfg_file = tmp_path / "ssh_config"
    cfg_file.write_text(cfg_text, encoding="utf-8")

    svc = RemoteManagerService(store_path=tmp_path / "vault.dat")
    res1 = svc.import_ssh_config(cfg_file)
    assert res1["imported"] == 3
    assert res1["skipped"] == 0
    # 再次导入应全部去重
    res2 = svc.import_ssh_config(cfg_file)
    assert res2["imported"] == 0
    assert res2["skipped"] == 3

    exported = svc.export_ssh_config()
    assert "Host prod-api" in exported
    assert "HostName 203.0.113.10" in exported
    assert "Port 2202" in exported
    assert "ProxyJump jumpbox" in exported

    api_host = next(h for h in svc.list_hosts() if h["name"] == "prod-api")
    cmd = svc.format_ssh_command(api_host)
    assert "-p 2202" in cmd
    assert "-J jumpbox" in cmd
    assert "deploy@203.0.113.10" in cmd
    copy_id = svc.build_ssh_copy_id_command(api_host, "/tmp/id_test.pub")
    assert "ssh-copy-id" in copy_id and "-p 2202" in copy_id


def test_rdp_generation_roundtrip_and_vnc_uri():
    item = {
        "name": "Dev Box",
        "protocol": "rdp",
        "host": "10.1.2.3",
        "port": 3390,
        "username": "alice",
        "rdp_options": {
            "fullscreen": False,
            "width": 1440,
            "height": 900,
            "clipboard": True,
            "drives": True,
            "domain": "MYDOM",
            "gateway": "gw.example.com",
        },
    }
    rdp_text = RemoteManagerService.generate_rdp_content(item)
    assert "full address:s:10.1.2.3:3390" in rdp_text
    assert "username:s:MYDOM\\alice" in rdp_text
    assert "screen mode id:i:1" in rdp_text
    assert "drivestoredirect:s:*" in rdp_text
    assert "gatewayhostname:s:gw.example.com" in rdp_text

    parsed = RemoteManagerService.parse_rdp_content(rdp_text, name_fallback="Dev Box")
    assert parsed["host"] == "10.1.2.3"
    assert parsed["port"] == 3390
    assert parsed["username"] == "alice"
    assert parsed["rdp_options"]["domain"] == "MYDOM"
    assert parsed["rdp_options"]["fullscreen"] is False
    assert parsed["rdp_options"]["drives"] is True

    uri = RemoteManagerService.build_vnc_uri(
        {"host": "192.168.1.9", "port": 5901, "username": "u", "password": "p@ss/1"},
        override_host="127.0.0.1",
        override_port=59999,
    )
    assert uri == "vnc://u@127.0.0.1:59999"
    assert "p%40ss" not in uri and "p@ss" not in uri


def test_remote_tcp_probe():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(2)
        open_port = srv.getsockname()[1]
        res = RemoteManagerService.probe_hosts([
            {"id": "open", "host": "127.0.0.1", "port": open_port},
            {"id": "closed", "host": "127.0.0.1", "port": 1},
        ], timeout=1.0)
        assert res["open"]["reachable"] is True
        assert res["open"]["latency_ms"] >= 0
        assert res["closed"]["reachable"] is False


# ═══════════════════════════════════════════════════════════════════
# 2. CloudDnsService (5 大服务商签名、CRUD、BIND Zone)
# ═══════════════════════════════════════════════════════════════════


def test_cloud_dns_account_vault_encryption_and_masking(tmp_path: Path):
    store = tmp_path / "cloud_dns.dat"
    svc = CloudDnsService(store_path=store)
    acc = svc.save_account(
        provider="cloudflare",
        name="主站 CF",
        credentials={"api_token": "cf_live_super_secret_token_123456"},
    )
    raw = store.read_text(encoding="utf-8")
    assert "cf_live_super_secret_token_123456" not in raw

    reloaded = CloudDnsService(store_path=store)
    masked = reloaded.list_accounts(mask_secrets=True)
    assert len(masked) == 1
    assert "super_secret" not in masked[0]["credentials"]["api_token"]
    assert reloaded.get_account(acc["id"])["credentials"]["api_token"] == "cf_live_super_secret_token_123456"
    assert reloaded.delete_account(acc["id"]) is True
    assert reloaded.list_accounts() == []


def test_cloud_dns_official_signatures():
    fixed_dt = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)

    # 1. Alidns V3 ACS3-HMAC-SHA256
    url, headers = CloudDnsService.sign_alidns_v3(
        "LTAI_TEST_AK", "TEST_SECRET", "DescribeDomains", {"PageSize": 100},
        now_utc=fixed_dt, nonce="fixednonce123",
    )
    assert url == "https://alidns.aliyuncs.com/?PageSize=100"
    assert headers["x-acs-action"] == "DescribeDomains"
    assert headers["x-acs-date"] == "2026-12-04T10:00:00Z"
    assert headers["Authorization"].startswith(
        "ACS3-HMAC-SHA256 Credential=LTAI_TEST_AK,SignedHeaders=host;x-acs-action;x-acs-content-sha256;x-acs-date;x-acs-signature-nonce;x-acs-version,Signature="
    )
    sig_hex = headers["Authorization"].split("Signature=")[1]
    assert len(sig_hex) == 64

    # 2. Tencent DNSPod TC3-HMAC-SHA256
    t_url, t_headers, t_body = CloudDnsService.sign_tencent_tc3(
        "AKID_TEST", "TENCENT_SECRET", "DescribeDomainList", {"Limit": 100},
        timestamp=1796378400,
    )
    assert t_url == "https://dnspod.tencentcloudapi.com/"
    assert t_body == b'{"Limit":100}'
    assert t_headers["X-TC-Action"] == "DescribeDomainList"
    assert t_headers["Authorization"].startswith("TC3-HMAC-SHA256 Credential=AKID_TEST/")
    assert "SignedHeaders=content-type;host;x-tc-action, Signature=" in t_headers["Authorization"]

    # 3. HuaweiCloud SDK-HMAC-SHA256
    h_headers = CloudDnsService.sign_huawei_sdk(
        "HW_AK", "HW_SK", "GET", "https://dns.myhuaweicloud.com/v2/zones?limit=100",
        now_utc=fixed_dt,
    )
    assert h_headers["X-Sdk-Date"] == "20261204T100000Z"
    assert h_headers["Authorization"].startswith(
        "SDK-HMAC-SHA256 Access=HW_AK, SignedHeaders=host;x-sdk-date, Signature="
    )


@pytest.mark.parametrize("provider", list(PROVIDER_META.keys()))
def test_cloud_dns_all_5_providers_mock_roundtrip(tmp_path: Path, provider: str):
    """用 httpx.MockTransport 验证 5 大云厂商的 list_zones / list_records / upsert / delete 协议链路。"""
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if provider == "cloudflare":
            if "/zones?" in url:
                return httpx.Response(200, json={"success": True, "result": [{"id": "z1", "name": "demo.dev", "status": "active"}]})
            if request.method == "GET":
                return httpx.Response(200, json={"success": True, "result": [{"id": "r1", "name": "www.demo.dev", "type": "A", "content": "1.2.3.4", "ttl": 1, "proxied": True}]})
            if request.method in ("POST", "PUT"):
                return httpx.Response(200, json={"success": True, "result": {"id": "r2"}})
            return httpx.Response(200, json={"success": True, "result": {"id": "r2"}})
        if provider == "alidns":
            act = request.headers.get("x-acs-action")
            if act == "DescribeDomains":
                return httpx.Response(200, json={"Domains": {"Domain": [{"DomainName": "demo.dev", "RecordCount": 2}]}})
            if act == "DescribeDomainRecords":
                return httpx.Response(200, json={"DomainRecords": {"Record": [{"RecordId": "101", "RR": "www", "Type": "A", "Value": "1.2.3.4", "TTL": 600}]}})
            if act in ("AddDomainRecord", "UpdateDomainRecord"):
                return httpx.Response(200, json={"RecordId": "102"})
            return httpx.Response(200, json={"RecordId": "102"})
        if provider == "dnspod":
            act = request.headers.get("X-TC-Action")
            if act == "DescribeDomainList":
                return httpx.Response(200, json={"Response": {"DomainList": [{"DomainId": 1, "Name": "demo.dev", "Status": "ENABLE"}]}})
            if act == "DescribeRecordList":
                return httpx.Response(200, json={"Response": {"RecordList": [{"RecordId": 201, "Name": "www", "Type": "A", "Value": "1.2.3.4", "TTL": 600, "Line": "默认"}]}})
            return httpx.Response(200, json={"Response": {"RecordId": 202}})
        if provider == "huaweicloud":
            if "/recordsets" not in url:
                return httpx.Response(200, json={"zones": [{"id": "hz1", "name": "demo.dev.", "status": "ACTIVE"}]})
            if request.method == "GET":
                return httpx.Response(200, json={"recordsets": [{"id": "hr1", "name": "www.demo.dev.", "type": "A", "records": ["1.2.3.4"], "ttl": 300}]})
            return httpx.Response(200, json={"id": "hr2"})
        # porkbun
        if "/domain/listAll" in url:
            return httpx.Response(200, json={"status": "SUCCESS", "domains": [{"domain": "demo.dev", "status": "ACTIVE"}]})
        if "/dns/retrieve/" in url:
            return httpx.Response(200, json={"status": "SUCCESS", "records": [{"id": "pr1", "name": "www.demo.dev", "type": "A", "content": "1.2.3.4", "ttl": "600"}]})
        return httpx.Response(200, json={"status": "SUCCESS", "id": "pr2"})

    creds_map = {
        "cloudflare": {"api_token": "tok"},
        "alidns": {"access_key_id": "ak", "access_key_secret": "sk"},
        "dnspod": {"secret_id": "sid", "secret_key": "skey"},
        "huaweicloud": {"access_key": "ak", "secret_key": "sk"},
        "porkbun": {"api_key": "pk", "secret_key": "sk"},
    }
    svc = CloudDnsService(store_path=tmp_path / f"{provider}.dat")
    acc = svc.save_account(provider=provider, name=provider, credentials=creds_map[provider])

    orig_client = httpx.Client

    def _mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    with patch("services.cloud_dns_service.httpx.Client", side_effect=_mock_client):
        zones = svc.list_zones(acc["id"])
        assert zones and zones[0]["name"] == "demo.dev"
        recs = svc.list_records(acc["id"], zones[0]["id"], "demo.dev")
        assert recs and recs[0]["rr"] == "www" and recs[0]["value"] == "1.2.3.4"
        created = svc.upsert_record(acc["id"], zones[0]["id"], "demo.dev", rr="api", rtype="A", value="5.6.7.8")
        assert created["id"]
        assert svc.delete_record(acc["id"], zones[0]["id"], "demo.dev", created["id"]) is True


def test_bind_zone_export_and_parse_roundtrip():
    records = [
        {"rr": "@", "type": "A", "value": "1.2.3.4", "ttl": 600},
        {"rr": "www", "type": "CNAME", "value": "demo.dev", "ttl": 300},
        {"rr": "@", "type": "MX", "value": "mail.demo.dev", "priority": 10, "ttl": 600},
        {"rr": "_dmarc", "type": "TXT", "value": "v=DMARC1; p=none", "ttl": 600},
    ]
    zone_txt = CloudDnsService.export_bind_zone("demo.dev", records)
    assert "$ORIGIN demo.dev." in zone_txt
    parsed = CloudDnsService.parse_bind_zone("demo.dev", zone_txt)
    assert len(parsed) == 4
    by_type = {r["type"]: r for r in parsed}
    assert by_type["A"]["rr"] == "@" and by_type["A"]["value"] == "1.2.3.4"
    assert by_type["CNAME"]["rr"] == "www" and by_type["CNAME"]["value"] == "demo.dev"
    assert by_type["MX"]["priority"] == 10 and by_type["MX"]["value"] == "mail.demo.dev"
    assert by_type["TXT"]["value"] == "v=DMARC1; p=none"


def test_mcp_remote_and_cloud_dns_tools():
    import mcp_server.app  # noqa: F401 - 确保 handlers 已注册
    from mcp_server.handlers import get_handler
    from mcp_server.tool_ids import TOOL_ID_MAP

    assert "dev.remote_manager" in TOOL_ID_MAP
    assert "dev.cloud_dns" in TOOL_ID_MAP

    dev_fn = get_handler("mtools_dev")
    res_rdp = json.loads(dev_fn(action="remote_manager", remote_op="export_rdp", host="10.0.0.5", username="admin"))
    assert res_rdp["ok"] is True
    assert "full address:s:10.0.0.5" in res_rdp["rdp"]

    res_zone = json.loads(dev_fn(
        action="cloud_dns",
        dns_op="parse_zone",
        domain="demo.dev",
        text="@ 600 IN A 9.9.9.9\nblog 300 IN CNAME demo.dev.\n",
    ))
    assert res_zone["ok"] is True
    assert len(res_zone["records"]) == 2
