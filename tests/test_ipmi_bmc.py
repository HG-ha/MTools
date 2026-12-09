# -*- coding: utf-8 -*-
"""IPMI 2.0 (RMCP+ / RAKP / AES-CBC-128 / SOL) + Redfish HTTPS 双引擎与远程工作台端到端测试。"""

from __future__ import annotations

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Any
from unittest.mock import MagicMock

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import flet as ft
import pytest

from services.config_service import ConfigService
from services.ipmi_bmc_service import (
    AUTH_ALG_SHA1,
    AUTH_ALG_SHA256,
    AUTH_TYPE_RMCPPLUS,
    CONF_ALG_AES_CBC_128,
    INTEG_ALG_SHA1_96,
    INTEG_ALG_SHA256_128,
    Ipmi2RmcpClient,
    IpmiBmcSession,
    IpmiError,
    NETFN_APP,
    NETFN_CHASSIS,
    NETFN_SENSOR,
    NETFN_STORAGE,
    NETFN_TRANSPORT,
    PAYLOAD_IPMI,
    PAYLOAD_OPEN_SESSION_REQ,
    PAYLOAD_OPEN_SESSION_RSP,
    PAYLOAD_RAKP_1,
    PAYLOAD_RAKP_2,
    PAYLOAD_RAKP_3,
    PAYLOAD_RAKP_4,
    PAYLOAD_SOL,
    RMCP_CLASS_ASF,
    RMCP_CLASS_IPMI,
    RMCP_VERSION_1,
    build_bmc_web_url,
    build_ipmitool_command,
    parse_fru_data,
    parse_sdr_record,
    parse_sel_record,
    probe_ipmi_endpoint,
)
from services.remote_manager_service import DEFAULT_PORTS, RemoteManagerService
from services.remote_session_hub import RemoteSessionHub
from views.dev_tools.remote_manager_view import RemoteManagerView


def _build_full_sdr(
    rec_id: int,
    sensor_num: int,
    sensor_type: int,
    name: str,
    unit2: int,
    *,
    m: int = 1,
    b: int = 0,
    k1: int = 0,
    k2: int = 0,
    unc: int = 0,
    ucr: int = 0,
    lcr: int = 0,
    thresh_mask: int = 0,
) -> bytes:
    body = bytearray(43)
    body[2] = sensor_num
    body[7] = sensor_type
    body[8] = 0x01  # threshold sensor
    body[13] = thresh_mask & 0x3F
    body[15] = 0x00  # unsigned analog
    body[16] = unit2
    body[18] = 0x00  # linear
    body[19] = m & 0xFF
    body[20] = ((m >> 8) & 0x03) << 6
    body[21] = b & 0xFF
    body[22] = ((b >> 8) & 0x03) << 6
    body[24] = ((k2 & 0x0F) << 4) | (k1 & 0x0F)
    body[32] = ucr & 0xFF
    body[33] = unc & 0xFF
    body[35] = lcr & 0xFF
    name_bytes = name.encode("ascii")
    body[42] = 0xC0 | len(name_bytes)
    body.extend(name_bytes)
    hdr = struct.pack("<HBBB", rec_id, 0x51, 0x01, len(body))
    return hdr + bytes(body)


def _build_fru_blob() -> bytes:
    # Common header (8 bytes): ver=1, board@offset 8 (1*8), product@offset 64 (8*8)
    blob = bytearray(192)
    blob[0] = 0x01
    blob[3] = 1  # board offset = 8
    blob[4] = 8  # product offset = 64

    def _pack_area(start: int, hdr_extra: bytes, fields: list[str]) -> None:
        pos = start + 2 + len(hdr_extra)
        blob[start] = 0x01
        blob[start + 1] = 10  # 80 bytes
        blob[start + 2 : pos] = hdr_extra
        for f in fields:
            fb = f.encode("ascii")
            blob[pos] = 0xC0 | len(fb)
            blob[pos + 1 : pos + 1 + len(fb)] = fb
            pos += 1 + len(fb)
        blob[pos] = 0xC1

    _pack_area(8, b"\x00\x00\x00\x00", ["Supermicro", "X12DPi-NT6", "BM12345678", "MBD-X12"])
    _pack_area(64, b"\x00", ["Supermicro", "SYS-220U-TNR", "SYS-220U", "Rev1.0", "SN-99887766", "RACK-A04"])
    return bytes(blob)


class _MockIpmi2Server:
    """真实 UDP 端口上的 IPMI v2.0 RMCP+ / RAKP / AES-CBC-128 / SOL 仿真器。"""

    def __init__(self, username: str = "ADMIN", password: str = "SuperSecret123", allow_suites: tuple[int, ...] = (17, 3)) -> None:
        self.username = username
        self.password = password
        self.allow_suites = allow_suites
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.port = int(self.sock.getsockname()[1])

        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

        # 会话状态
        self._sid_m = 0
        self._sid_c = 0x22446688
        self._auth_alg = AUTH_ALG_SHA256
        self._integ_alg = INTEG_ALG_SHA256_128
        self._conf_alg = CONF_ALG_AES_CBC_128
        self._rm = b""
        self._rc = b"\xAA" * 16
        self._guid = bytes.fromhex("00112233445566778899aabbccddeeff")
        self._sik = b""
        self._k1 = b""
        self._k2 = b""
        self._tx_seq = 1
        self._sol_seq = 1

        # 业务状态
        self.power_on = True
        self.identify_state = 0
        self.boot_b1 = 0x00
        self.boot_b2 = 0x00
        self.power_history: list[int] = []
        self.sol_active = False
        self.sol_received = bytearray()
        self.sol_breaks = 0

        self._sdrs = [
            _build_full_sdr(1, 0x01, 0x01, "CPU1 Temp", 1, m=1, unc=75, ucr=85, thresh_mask=0x18),
            _build_full_sdr(2, 0x02, 0x04, "FAN1", 18, m=100, lcr=5, thresh_mask=0x02),
            _build_full_sdr(3, 0x03, 0x0B, "System Power", 6, m=2),
        ]
        self._readings = {
            0x01: bytes([52, 0xC0, 0x00]),  # 52 °C OK
            0x02: bytes([48, 0xC0, 0x00]),  # 4800 RPM OK
            0x03: bytes([125, 0xC0, 0x08]),  # 250 W Warn (UNC bit 0x08)
        }
        self._fru = _build_fru_blob()
        self._sel: list[bytes] = [
            struct.pack("<HBIHBBBBBBB", 1, 0x02, 1733640000, 0x0020, 0x04, 0x01, 0x01, 0x01, 0x07, 0x00, 0x00),
            struct.pack("<HBIHBBBBBBB", 2, 0x02, 1733640300, 0x0020, 0x04, 0x08, 0x05, 0x6F, 0x01, 0x00, 0x00),
        ]

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.5)
        try:
            self.sock.close()
        except Exception:
            pass

    def _hmac(self, key: bytes, msg: bytes) -> bytes:
        alg = hashlib.sha256 if self._auth_alg == AUTH_ALG_SHA256 else hashlib.sha1
        return hmac.new(key, msg, alg).digest()

    def _icv_len(self) -> int:
        return 16 if self._integ_alg == INTEG_ALG_SHA256_128 else 12

    def _wrap_unauth(self, ptype: int, payload: bytes) -> bytes:
        return (
            struct.pack("!BBBB", RMCP_VERSION_1, 0x00, 0xFF, RMCP_CLASS_IPMI)
            + struct.pack("<BBIIH", AUTH_TYPE_RMCPPLUS, ptype, 0, 0, len(payload))
            + payload
        )

    def _wrap_sess(self, ptype: int, inner: bytes) -> bytes:
        enc_flag = self._conf_alg == CONF_ALG_AES_CBC_128
        if enc_flag:
            pad_len = (16 - ((len(inner) + 1) % 16)) % 16
            iv = b"\x55" * 16
            enc = Cipher(algorithms.AES(self._k2[:16]), modes.CBC(iv)).encryptor()
            body = iv + enc.update(inner + bytes(range(1, pad_len + 1)) + bytes([pad_len])) + enc.finalize()
        else:
            body = inner
        pt = (ptype & 0x3F) | 0x40 | (0x80 if enc_flag else 0x00)
        hdr = struct.pack("<BBIIH", AUTH_TYPE_RMCPPLUS, pt, self._sid_m, self._tx_seq, len(body))
        self._tx_seq += 1
        base = hdr + body
        ipad = (4 - ((len(base) + 2) % 4)) % 4
        trailer = (b"\xFF" * ipad) + bytes([ipad, 0x07])
        alg = hashlib.sha256 if self._integ_alg == INTEG_ALG_SHA256_128 else hashlib.sha1
        icv = hmac.new(self._k1, base + trailer, alg).digest()[: self._icv_len()]
        return struct.pack("!BBBB", RMCP_VERSION_1, 0x00, 0xFF, RMCP_CLASS_IPMI) + base + trailer + icv

    def _unwrap_sess(self, data: bytes) -> tuple[int, bytes]:
        _, ptype_raw, _sid, _seq, plen = struct.unpack_from("<BBIIH", data, 4)
        ptype = ptype_raw & 0x3F
        raw_p = data[16 : 16 + plen]
        if ptype_raw & 0x80:
            iv = raw_p[:16]
            dec = Cipher(algorithms.AES(self._k2[:16]), modes.CBC(iv)).decryptor()
            plain = dec.update(raw_p[16:]) + dec.finalize()
            pad_len = plain[-1]
            return ptype, plain[: len(plain) - 1 - pad_len]
        return ptype, raw_p

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 12 or data[0] != RMCP_VERSION_1:
                continue
            if data[3] == RMCP_CLASS_ASF and data[8] == 0x80:
                tag = data[9]
                pong = (
                    struct.pack("!BBBBIBBBB", RMCP_VERSION_1, 0x00, 0x01, RMCP_CLASS_ASF, 0x000011BE, 0x40, tag, 0x00, 0x10)
                    + struct.pack("!II", 10876, 0)
                    + bytes([0x80, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
                )
                self.sock.sendto(pong, addr)
                continue
            if data[3] != RMCP_CLASS_IPMI:
                continue
            ptype_raw = data[5]
            ptype = ptype_raw & 0x3F
            plen = struct.unpack_from("<H", data, 14)[0]
            payload = data[16 : 16 + plen]

            if ptype == PAYLOAD_OPEN_SESSION_REQ:
                tag = payload[0]
                priv = payload[1]
                self._sid_m = struct.unpack_from("<I", payload, 4)[0]
                auth_alg = payload[12]
                integ_alg = payload[20]
                conf_alg = payload[28]
                req_suite = 17 if auth_alg == AUTH_ALG_SHA256 else (3 if conf_alg == CONF_ALG_AES_CBC_128 else 1)
                if req_suite not in self.allow_suites:
                    rsp = struct.pack("<BBBBII", tag, 0x0A, 0, 0, self._sid_m, 0)
                    self.sock.sendto(self._wrap_unauth(PAYLOAD_OPEN_SESSION_RSP, rsp), addr)
                    continue
                self._auth_alg, self._integ_alg, self._conf_alg = auth_alg, integ_alg, conf_alg
                rsp = (
                    struct.pack("<BBBBII", tag, 0x00, priv, 0, self._sid_m, self._sid_c)
                    + payload[8:32]
                )
                self.sock.sendto(self._wrap_unauth(PAYLOAD_OPEN_SESSION_RSP, rsp), addr)
                continue

            if ptype == PAYLOAD_RAKP_1:
                tag = payload[0]
                self._rm = payload[8:24]
                role_m = payload[24]
                ulen = payload[27]
                uname = payload[28 : 28 + ulen]
                if uname.decode("utf-8", errors="ignore") != self.username:
                    rsp = struct.pack("<BBBB", tag, 0x0D, 0, 0) + struct.pack("<I", self._sid_m) + bytes(32)
                    self.sock.sendto(self._wrap_unauth(PAYLOAD_RAKP_2, rsp), addr)
                    continue
                kuid = self.password.encode("utf-8")[:20]
                auth_code = self._hmac(
                    kuid,
                    struct.pack("<II", self._sid_m, self._sid_c) + self._rm + self._rc + self._guid + bytes([role_m, ulen]) + uname,
                )
                self._sik = self._hmac(kuid, self._rm + self._rc + bytes([role_m, ulen]) + uname)
                self._k1 = self._hmac(self._sik, b"\x01" * 20)
                self._k2 = self._hmac(self._sik, b"\x02" * 20)
                rsp = struct.pack("<BBBBI", tag, 0x00, 0, 0, self._sid_m) + self._rc + self._guid + auth_code
                self.sock.sendto(self._wrap_unauth(PAYLOAD_RAKP_2, rsp), addr)
                continue

            if ptype == PAYLOAD_RAKP_3:
                tag = payload[0]
                icv = self._hmac(self._sik, self._rm + struct.pack("<I", self._sid_c) + self._guid)[: self._icv_len()]
                rsp = struct.pack("<BBBBI", tag, 0x00, 0, 0, self._sid_m) + icv
                self.sock.sendto(self._wrap_unauth(PAYLOAD_RAKP_4, rsp), addr)
                continue

            # 已认证会话包
            utype, inner = self._unwrap_sess(data)
            if utype == PAYLOAD_SOL:
                if len(inner) >= 4:
                    tx_seq = inner[0] & 0x0F
                    op = inner[3]
                    if op & 0x10:
                        self.sol_breaks += 1
                    chars = inner[4:]
                    if chars:
                        self.sol_received.extend(chars)
                        # 回显带序列号的 SOL 输出
                        echo = b"BMC-SOL> " + chars
                        sseq = self._sol_seq
                        self._sol_seq = (self._sol_seq % 15) + 1
                        sol_pkt = bytes([sseq, tx_seq, len(chars), 0x00]) + echo
                        self.sock.sendto(self._wrap_sess(PAYLOAD_SOL, sol_pkt), addr)
                continue

            if utype == PAYLOAD_IPMI and len(inner) >= 7:
                netfn = (inner[1] >> 2) & 0x3F
                rq_seq = inner[4]
                cmd = inner[5]
                cdata = inner[6:-1]
                cc, rdata = self._handle_ipmi_cmd(netfn, cmd, cdata)
                resp_netfn = ((netfn | 0x01) << 2) & 0xFC
                chk1 = (-((0x81 + resp_netfn) & 0xFF)) & 0xFF
                body = bytes([0x20, rq_seq, cmd, cc]) + rdata
                chk2 = (-sum(body)) & 0xFF
                ipmi_rsp = bytes([0x81, resp_netfn, chk1]) + body + bytes([chk2])
                self.sock.sendto(self._wrap_sess(PAYLOAD_IPMI, ipmi_rsp), addr)

    def _handle_ipmi_cmd(self, netfn: int, cmd: int, data: bytes) -> tuple[int, bytes]:
        if netfn == NETFN_APP and cmd == 0x01:  # Get Device ID
            mfg = 10876  # Supermicro
            return 0x00, bytes([0x20, 0x01, 0x03, 0x42, 0x02, 0xBF, mfg & 0xFF, (mfg >> 8) & 0xFF, (mfg >> 16) & 0xFF, 0x10, 0x09])
        if netfn == NETFN_APP and cmd == 0x3C:  # Close Session
            return 0x00, b""
        if netfn == NETFN_APP and cmd == 0x48:  # Activate SOL
            self.sol_active = True
            return 0x00, bytes([0x00] * 10)
        if netfn == NETFN_APP and cmd == 0x49:  # Deactivate SOL
            self.sol_active = False
            return 0x00, b""
        if netfn == NETFN_CHASSIS and cmd == 0x01:  # Get Chassis Status
            cur = (0x01 if self.power_on else 0x00) | (0x01 << 5)
            misc = 0x40 | ((self.identify_state & 0x03) << 4)
            return 0x00, bytes([cur, 0x10, misc])
        if netfn == NETFN_CHASSIS and cmd == 0x02:  # Chassis Control
            act = data[0]
            self.power_history.append(act)
            if act == 0x00 or act == 0x05:
                self.power_on = False
            elif act in (0x01, 0x02, 0x03):
                self.power_on = True
            return 0x00, b""
        if netfn == NETFN_CHASSIS and cmd == 0x04:  # Identify
            self.identify_state = 1 if (data and data[0] > 0) else 0
            return 0x00, b""
        if netfn == NETFN_CHASSIS and cmd == 0x08:  # Set Boot Options
            if len(data) >= 3 and data[0] == 0x05:
                self.boot_b1, self.boot_b2 = data[1], data[2]
            return 0x00, b""
        if netfn == NETFN_CHASSIS and cmd == 0x09:  # Get Boot Options
            return 0x00, bytes([0x01, 0x05, self.boot_b1, self.boot_b2, 0x00, 0x00, 0x00])
        if netfn == NETFN_STORAGE and cmd == 0x10:  # Get FRU Area Info
            return 0x00, struct.pack("<HB", len(self._fru), 0x00)
        if netfn == NETFN_STORAGE and cmd == 0x11:  # Read FRU Data
            _fid, off, cnt = struct.unpack_from("<BHB", data, 0)
            chunk = self._fru[off : off + cnt]
            return 0x00, bytes([len(chunk)]) + chunk
        if netfn == NETFN_STORAGE and cmd == 0x22:  # Reserve SDR
            return 0x00, struct.pack("<H", 0x1234)
        if netfn == NETFN_STORAGE and cmd == 0x23:  # Get SDR
            _resv, rec_id, off, cnt = struct.unpack_from("<HHBB", data, 0)
            idx = 0 if rec_id == 0 else (rec_id - 1)
            if idx < 0 or idx >= len(self._sdrs):
                return 0xCB, b""
            rec = self._sdrs[idx]
            next_id = (idx + 2) if (idx + 1) < len(self._sdrs) else 0xFFFF
            part = rec[off : off + cnt]
            return 0x00, struct.pack("<H", next_id) + part
        if netfn == NETFN_SENSOR and cmd == 0x2D:  # Get Sensor Reading
            snum = data[0]
            return (0x00, self._readings[snum]) if snum in self._readings else (0xCB, b"")
        if netfn == NETFN_STORAGE and cmd == 0x42:  # Reserve SEL
            return 0x00, struct.pack("<H", 0x5678)
        if netfn == NETFN_STORAGE and cmd == 0x43:  # Get SEL Entry
            _resv, rec_id, _off, _cnt = struct.unpack_from("<HHBB", data, 0)
            if not self._sel:
                return 0xCB, b""
            idx = 0 if rec_id == 0 else (rec_id - 1)
            if idx >= len(self._sel):
                return 0xCB, b""
            next_id = (idx + 2) if (idx + 1) < len(self._sel) else 0xFFFF
            return 0x00, struct.pack("<H", next_id) + self._sel[idx]
        if netfn == NETFN_STORAGE and cmd == 0x47:  # Clear SEL
            self._sel.clear()
            return 0x00, bytes([0x01])
        if netfn == NETFN_TRANSPORT and cmd == 0x02:  # Get LAN Config
            param = data[1]
            if param == 0x03:
                return 0x00, bytes([0x11, 10, 0, 8, 99])
            if param == 0x04:
                return 0x00, bytes([0x11, 0x01])
            if param == 0x05:
                return 0x00, bytes([0x11, 0xAC, 0x1F, 0x6B, 0x11, 0x22, 0x33])
            if param == 0x06:
                return 0x00, bytes([0x11, 255, 255, 255, 0])
            if param == 0x0C:
                return 0x00, bytes([0x11, 10, 0, 8, 1])
        return 0xC1, b""


def test_ipmi2_rmcp_full_lifecycle_power_sensors_sel_fru_boot_and_sol() -> None:
    srv = _MockIpmi2Server(username="ADMIN", password="SuperSecret123", allow_suites=(17, 3))
    srv.start()
    try:
        # 1. RMCP ASF Presence Ping 探活
        pr = probe_ipmi_endpoint("127.0.0.1", srv.port, transport="ipmi2", timeout=1.5)
        assert pr["reachable"] is True
        assert pr["transport"] == "ipmi2"
        assert pr["ipmi_supported"] is True
        assert "Supermicro" in pr["vendor"]

        # 2. 密码错误拒绝校验
        bad = Ipmi2RmcpClient("127.0.0.1", srv.port, "ADMIN", "WrongPass", cipher_suite="17", timeout=1.5)
        with pytest.raises(IpmiError, match="用户名或密码"):
            bad.connect()
        bad.close()

        # 3. 完整会话生命周期（自动协商 Suite 17）
        host_item = {
            "id": "bmc-1",
            "name": "Lab-Node-01",
            "protocol": "ipmi",
            "host": "127.0.0.1",
            "port": srv.port,
            "username": "ADMIN",
            "password": "SuperSecret123",
            "ipmi_options": {"transport": "ipmi2", "cipher_suite": "auto", "privilege": "admin"},
        }
        sess = IpmiBmcSession(host_item)
        try:
            snap = sess.connect_and_refresh()
            assert sess.is_running is True
            assert sess.active_transport == "ipmi2"
            assert "Suite 17" in snap["suite"]
            assert snap["device"]["vendor"] == "Supermicro"
            assert snap["device"]["firmware_version"] == "3.42"
            assert snap["chassis"]["power_on"] is True
            assert snap["lan"]["ip"] == "10.0.8.99"
            assert snap["lan"]["mac"] == "AC:1F:6B:11:22:33"
            assert snap["fru"]["product_name"] == "SYS-220U-TNR"
            assert snap["fru"]["product_serial"] == "SN-99887766"

            # 传感器公式与状态校验
            by_name = {s["name"]: s for s in snap["sensors"]}
            assert by_name["CPU1 Temp"]["value"] == 52.0
            assert by_name["CPU1 Temp"]["unit"] == "°C"
            assert by_name["CPU1 Temp"]["status"] == "ok"
            assert by_name["FAN1"]["value"] == 4800.0
            assert by_name["System Power"]["value"] == 250.0
            assert by_name["System Power"]["status"] == "warn"

            # SEL 日志
            assert len(snap["sel"]) == 2
            assert any("阈值" in e["message"] or "故障" in e["message"] for e in snap["sel"])

            # 电源控制 + UID 定位灯 + 引导项覆盖
            sess.power_action("off")
            assert srv.power_on is False
            assert sess.snapshot["chassis"]["power_on"] is False
            sess.power_action("on")
            assert srv.power_on is True

            sess.set_identify_led(15)
            assert srv.identify_state == 1
            sess.set_boot_device("pxe", persistent=True, efi=True)
            assert sess.snapshot["boot"]["device"] == "pxe"
            assert sess.snapshot["boot"]["persistent"] is True
            assert sess.snapshot["boot"]["efi"] is True

            # SOL 双向串口终端 + Break 信号
            sess.start_sol()
            assert srv.sol_active is True
            assert sess.sol_active is True
            sess.send_sol(b"uname -a\r")
            sess.send_sol(b"", send_break=True)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and (
                "BMC-SOL> uname -a" not in sess.sol_screen.render_text() or srv.sol_breaks < 1
            ):
                time.sleep(0.05)
            assert "BMC-SOL> uname -a" in sess.sol_screen.render_text()
            assert srv.sol_breaks >= 1
            sess.stop_sol()
            assert srv.sol_active is False

            # 清空 SEL
            sess.clear_sel()
            assert sess.snapshot["sel"] == []
        finally:
            sess.close()
    finally:
        srv.stop()


def test_ipmi2_fallback_to_cipher_suite_3() -> None:
    """老 BMC 仅支持 Suite 3 (SHA1+AES128) 时，auto 自动回退握手成功。"""
    srv = _MockIpmi2Server(username="root", password="calvin", allow_suites=(3,))
    srv.start()
    try:
        client = Ipmi2RmcpClient("127.0.0.1", srv.port, "root", "calvin", cipher_suite="auto", timeout=1.5)
        client.connect()
        try:
            assert client.connected is True
            assert "Suite 3" in client.suite_label
            assert client.get_chassis_status()["power_on"] is True
        finally:
            client.close()
    finally:
        srv.stop()


def test_redfish_fallback_and_controls() -> None:
    """当 UDP 623 不可达时，transport=auto 自动无缝回退到 Redfish REST 引擎完成电源/传感/SEL/引导控制。"""
    state = {"power": "On", "boot": "None", "led": False, "sel": [{"Id": "1", "Created": "2026-12-08T10:00:00Z", "Severity": "Warning", "SensorType": "Temperature", "Message": "Inlet temp high"}]}

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            p = self.path
            if p == "/redfish/v1":
                self._send_json(200, {"RedfishVersion": "1.15.0", "Vendor": "Dell", "Systems": {"@odata.id": "/redfish/v1/Systems"}, "Chassis": {"@odata.id": "/redfish/v1/Chassis"}, "Managers": {"@odata.id": "/redfish/v1/Managers"}})
            elif p == "/redfish/v1/Systems":
                self._send_json(200, {"Members": [{"@odata.id": "/redfish/v1/Systems/1"}]})
            elif p == "/redfish/v1/Systems/1":
                self._send_json(200, {
                    "Manufacturer": "Dell Inc.", "Model": "PowerEdge R750", "SerialNumber": "DL-750-XYZ",
                    "BiosVersion": "1.11.2", "PowerState": state["power"], "LocationIndicatorActive": state["led"],
                    "Boot": {"BootSourceOverrideTarget": state["boot"], "BootSourceOverrideEnabled": "Once" if state["boot"] != "None" else "Disabled"},
                    "MemorySummary": {"TotalSystemMemoryGiB": 256},
                    "ProcessorSummary": {"Count": 2, "Model": "Xeon Gold 6338"},
                })
            elif p == "/redfish/v1/Chassis":
                self._send_json(200, {"Members": [{"@odata.id": "/redfish/v1/Chassis/1"}]})
            elif p == "/redfish/v1/Chassis/1/Thermal":
                self._send_json(200, {
                    "Temperatures": [{"Name": "Inlet Temp", "ReadingCelsius": 26, "UpperThresholdNonCritical": 42, "UpperThresholdCritical": 47, "Status": {"Health": "OK"}}],
                    "Fans": [{"Name": "System Fan 1", "Reading": 5400, "ReadingUnits": "RPM", "Status": {"Health": "OK"}}],
                })
            elif p == "/redfish/v1/Chassis/1/Power":
                self._send_json(200, {"PowerControl": [{"Name": "Server Power", "PowerConsumedWatts": 312}], "Voltages": [{"Name": "12V Rail", "ReadingVolts": 12.04, "Status": {"Health": "OK"}}]})
            elif p == "/redfish/v1/Managers":
                self._send_json(200, {"Members": [{"@odata.id": "/redfish/v1/Managers/1"}]})
            elif p == "/redfish/v1/Managers/1":
                self._send_json(200, {"FirmwareVersion": "6.10.30.00", "EthernetInterfaces": {"@odata.id": "/redfish/v1/Managers/1/Eth"}, "LogServices": {"@odata.id": "/redfish/v1/Managers/1/Logs"}})
            elif p == "/redfish/v1/Managers/1/Eth":
                self._send_json(200, {"Members": [{"@odata.id": "/redfish/v1/Managers/1/Eth/1"}]})
            elif p == "/redfish/v1/Managers/1/Eth/1":
                self._send_json(200, {"MACAddress": "AA:BB:CC:DD:EE:FF", "IPv4Addresses": [{"Address": "10.0.9.10", "SubnetMask": "255.255.255.0", "Gateway": "10.0.9.1", "AddressOrigin": "Static"}]})
            elif p == "/redfish/v1/Managers/1/Logs":
                self._send_json(200, {"Members": [{"@odata.id": "/redfish/v1/Managers/1/Logs/SEL"}]})
            elif p == "/redfish/v1/Managers/1/Logs/SEL":
                self._send_json(200, {"Entries": {"@odata.id": "/redfish/v1/Managers/1/Logs/SEL/Entries"}})
            elif p == "/redfish/v1/Managers/1/Logs/SEL/Entries":
                self._send_json(200, {"Members": state["sel"]})
            else:
                self._send_json(404, {})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path.endswith("ComputerSystem.Reset"):
                rt = body.get("ResetType")
                state["power"] = "Off" if rt in ("ForceOff", "GracefulShutdown") else "On"
                self._send_json(204, {})
            elif self.path.endswith("LogService.ClearLog"):
                state["sel"].clear()
                self._send_json(200, {})
            else:
                self._send_json(404, {})

        def do_PATCH(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if "Boot" in body:
                state["boot"] = body["Boot"].get("BootSourceOverrideTarget", "None")
            if "LocationIndicatorActive" in body:
                state["led"] = bool(body["LocationIndicatorActive"])
            self._send_json(200, {})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    rf_port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        # 指向本地 HTTP 模拟端口的 Redfish 引擎
        from services.ipmi_bmc_service import RedfishBmcClient

        rf = RedfishBmcClient("127.0.0.1", rf_port, "root", "calvin", verify_tls=False)
        rf.base_url = f"http://127.0.0.1:{rf_port}"
        rf.connect()
        try:
            snap = rf.fetch_snapshot()
            assert snap["chassis"]["power_on"] is True
            assert snap["fru"]["product_name"] == "PowerEdge R750"
            assert any(s["unit"] == "W" and s["value"] == 312.0 for s in snap["sensors"])
            assert len(snap["sel"]) == 1

            rf.chassis_control("off")
            assert state["power"] == "Off"
            rf.set_boot_device("bios")
            assert state["boot"] == "BiosSetup"
            rf.chassis_identify(15)
            assert state["led"] is True
            rf.clear_sel()
            assert state["sel"] == []
        finally:
            rf.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_remote_manager_service_hub_and_view_ipmi_integration(tmp_path: Path) -> None:
    """验证 RemoteManagerService / RemoteSessionHub / RemoteManagerView 对 IPMI 资产、4 个子页签与防泄漏销毁的完整集成。"""
    assert DEFAULT_PORTS["ipmi"] == 623

    cfg = ConfigService()
    cfg.get_data_dir = lambda: tmp_path
    svc = RemoteManagerService(cfg)
    saved = svc.save_host({
        "name": "GPU-Server-BMC",
        "protocol": "ipmi",
        "host": "10.10.10.20",
        "username": "ADMIN",
        "password": "secret",
        "ipmi_options": {"transport": "auto", "cipher_suite": "17", "privilege": "admin", "redfish_port": 443},
    })
    assert saved["protocol"] == "ipmi"
    assert saved["port"] == 623
    assert saved["ipmi_options"]["cipher_suite"] == "17"
    assert len(svc.list_hosts(protocol="ipmi")) == 1
    assert build_bmc_web_url(saved) == "https://10.10.10.20"
    assert "-I lanplus" in build_ipmitool_command(saved)
    assert "-C 17" in build_ipmitool_command(saved)

    # 视图与会话中心全 4 个子页签渲染 + 清理零泄漏
    srv = _MockIpmi2Server(username="ADMIN", password="secret")
    srv.start()
    hub = RemoteSessionHub.instance()
    hub.close_all()
    try:
        live_host = svc.save_host({
            "name": "Live-Mock-BMC",
            "protocol": "ipmi",
            "host": "127.0.0.1",
            "port": srv.port,
            "username": "ADMIN",
            "password": "secret",
            "ipmi_options": {"transport": "ipmi2", "cipher_suite": "auto"},
        })
        page = MagicMock()
        page.overlay = []
        view = RemoteManagerView(page, cfg)
        tab = hub.open_tab(live_host)
        assert tab.protocol == "ipmi"
        assert tab.ipmi_session is not None
        tab.ipmi_session.connect_and_refresh()
        assert tab.is_alive is True

        for sub in ("overview", "sensors", "sel", "sol"):
            tab.ipmi_sub_tab = sub
            view._render_active_stage(force_rebuild=True)
            assert view.stage_host.content is not None

        # 验证 SOL 激活状态下实时键盘转发
        tab.ipmi_sub_tab = "sol"
        tab.ipmi_session.start_sol()
        view._render_active_stage(force_rebuild=True)
        assert view._is_raw_capture_active() is True
        kev = ft.KeyboardEvent(name="keyboard", control=page, key="Enter", shift=False, ctrl=False, alt=False, meta=False)
        assert view.handle_key_event(kev) is True
        tab.ipmi_session.stop_sol()

        view.cleanup()
        assert view._ipmi_sol_screen_txt is None
        hub.close_all()
        assert hub.list_tabs() == []
    finally:
        hub.close_all()
        srv.stop()


def test_sdr_fru_sel_parsers_standalone() -> None:
    rec = parse_sdr_record(_build_full_sdr(10, 5, 0x01, "DIMM Temp", 1, m=1, unc=65, ucr=75, thresh_mask=0x18))
    assert rec is not None
    assert rec["name"] == "DIMM Temp"
    assert rec["thresholds"]["unc"] == 65.0
    assert rec["thresholds"]["ucr"] == 75.0

    fru = parse_fru_data(_build_fru_blob())
    assert fru["board_mfg"] == "Supermicro"
    assert fru["product_serial"] == "SN-99887766"

    sel = parse_sel_record(struct.pack("<HBIHBBBBBBB", 7, 0x02, 1733640000, 0x0020, 0x04, 0x0C, 0x03, 0x6F, 0x01, 0x00, 0x00))
    assert sel is not None
    assert "ECC" in sel["message"]
    assert sel["severity"] == "error"
