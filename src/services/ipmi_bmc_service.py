# -*- coding: utf-8 -*-
"""零新增依赖纯 Python IPMI 2.0 (RMCP+ / RAKP / AES-CBC-128 / SOL) 与 Redfish HTTPS 双引擎 BMC 管理服务。

设计要点：
1. 纯 Python 实现标准 IPMI v2.0 over LAN (RMCP+ UDP 623)，原生复用已安装的 cryptography AES-CBC-128 与 stdlib HMAC-SHA256/SHA1，
   无需用户在 macOS / Windows / Linux 额外安装 ipmitool。
2. 支持 RMCP+ Cipher Suite 自动协商（Suite 17: RAKP-HMAC-SHA256 + HMAC-SHA256-128 + AES-CBC-128；
   Suite 3: RAKP-HMAC-SHA1 + HMAC-SHA1-96 + AES-CBC-128；Suite 1: 无加密回退）。
3. 覆盖完整带外运维能力：
   - RMCP ASF Presence Ping 探活与延迟测量
   - 设备与固件识别（Get Device ID / System GUID / IANA 厂商映射）
   - 电源状态与控制（Power On / Soft Shutdown / Power Off / Hard Reset / Power Cycle / UID 定位灯）
   - 下次引导项覆盖（PXE / Disk / BIOS / CD-ROM / Safe Mode，单次或持久）
   - 硬件传感器（Full & Compact SDR 线性/非线性换算 + Get Sensor Reading）
   - 系统事件日志（SEL 读取与清空）
   - FRU 硬件资产清单解析（Chassis / Board / Product 型号与序列号）
   - BMC 管理网口配置（IP / 掩码 / 网关 / MAC）
   - SOL (Serial-Over-LAN) 双向交互式串口终端（RMCP+ Payload 0x01 + Vt100ScreenBuffer）
4. 内置现代 BMC Redfish HTTPS REST 引擎（/redfish/v1），当 UDP 623 受限或用户指定 Redfish 时无缝接管同套数据结构。
5. 严格资源防泄漏：所有 UDP socket、后台 SOL / 保活线程与 HTTP 连接统一注册到 AppLifecycleRegistry，关闭即释放。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import math
import os
import shlex
import socket
import struct
import threading
import time
import uuid
from typing import Any, Callable, Optional

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import httpx

from services.ssh_pty_service import Vt100ScreenBuffer
from utils.lifecycle import AppLifecycleRegistry


# ── RMCP / IPMI 2.0 协议常量 ──

RMCP_VERSION_1 = 0x06
RMCP_CLASS_ASF = 0x06
RMCP_CLASS_IPMI = 0x07
ASF_IANA = 0x000011BE

AUTH_TYPE_RMCPPLUS = 0x06

PAYLOAD_IPMI = 0x00
PAYLOAD_SOL = 0x01
PAYLOAD_OPEN_SESSION_REQ = 0x10
PAYLOAD_OPEN_SESSION_RSP = 0x11
PAYLOAD_RAKP_1 = 0x12
PAYLOAD_RAKP_2 = 0x13
PAYLOAD_RAKP_3 = 0x14
PAYLOAD_RAKP_4 = 0x15

# 认证 / 完整性 / 加密算法 ID（IPMI v2.0 Table 13-17/18/19）
AUTH_ALG_SHA1 = 0x01
AUTH_ALG_SHA256 = 0x03

INTEG_ALG_SHA1_96 = 0x01
INTEG_ALG_SHA256_128 = 0x04

CONF_ALG_NONE = 0x00
CONF_ALG_AES_CBC_128 = 0x01

CIPHER_SUITES: dict[int, tuple[int, int, int, str]] = {
    17: (AUTH_ALG_SHA256, INTEG_ALG_SHA256_128, CONF_ALG_AES_CBC_128, "Suite 17 (SHA256 + AES128)"),
    3: (AUTH_ALG_SHA1, INTEG_ALG_SHA1_96, CONF_ALG_AES_CBC_128, "Suite 3 (SHA1 + AES128)"),
    1: (AUTH_ALG_SHA1, INTEG_ALG_SHA1_96, CONF_ALG_NONE, "Suite 1 (SHA1 无加密)"),
}

PRIVILEGE_LEVELS: dict[str, int] = {
    "user": 0x02,
    "operator": 0x03,
    "admin": 0x04,
    "administrator": 0x04,
}

# NetFn 常量
NETFN_CHASSIS = 0x00
NETFN_SENSOR = 0x04
NETFN_APP = 0x06
NETFN_STORAGE = 0x0A
NETFN_TRANSPORT = 0x0C

# 电源动作映射
POWER_ACTIONS: dict[str, tuple[int, str, str]] = {
    "on": (0x01, "On", "开机"),
    "soft": (0x05, "GracefulShutdown", "ACPI 软关机"),
    "off": (0x00, "ForceOff", "强制断电"),
    "reset": (0x03, "ForceRestart", "硬重启"),
    "cycle": (0x02, "PowerCycle", "断电重启"),
}

# 引导项映射: key -> (ipmi_boot_dev_byte, redfish_target, 中文标签)
BOOT_DEVICES: dict[str, tuple[int, str, str]] = {
    "none": (0x00, "None", "默认引导顺序"),
    "pxe": (0x04, "Pxe", "PXE 网络启动"),
    "disk": (0x08, "Hdd", "本地硬盘启动"),
    "bios": (0x18, "BiosSetup", "进入 BIOS / UEFI 设置"),
    "cdrom": (0x14, "Cd", "光驱 / 虚拟介质 (CD/ISO)"),
    "safe": (0x0C, "Hdd", "硬盘安全模式"),
    "diag": (0x10, "Diags", "诊断分区"),
}

_BOOT_CODE_TO_KEY: dict[int, str] = {v[0]: k for k, v in BOOT_DEVICES.items()}

_RMCP_STATUS_NAMES: dict[int, str] = {
    0x00: "成功",
    0x01: "BMC 会话资源不足",
    0x02: "无效会话 ID",
    0x03: "无效载荷类型",
    0x04: "无效认证算法",
    0x05: "无效完整性算法",
    0x06: "无匹配的认证载荷",
    0x07: "无匹配的完整性载荷",
    0x08: "会话未激活",
    0x09: "权限级别无效或不足",
    0x0A: "不支持的加密/完整性算法",
    0x0C: "非法参数",
    0x0D: "无效用户名或密码",
    0x0F: "完整性校验失败（密码错误或 Kg 密钥不匹配）",
    0x10: "无效加密算法",
    0x11: "当前套件未启用加密",
}

_IANA_VENDORS: dict[int, str] = {
    2: "IBM / Lenovo",
    11: "HPE (Hewlett-Packard)",
    232: "HPE (Compaq / iLO)",
    318: "APC / Schneider",
    343: "Intel",
    674: "Dell (iDRAC)",
    2011: "Huawei (iBMC)",
    4542: "ASF",
    6569: "Cisco",
    7154: "Fujitsu",
    10437: "Supermicro",
    10876: "Supermicro",
    19046: "Lenovo (XCC)",
    20974: "AMI (MegaRAC)",
    26068: "ASRock Rack",
    37945: "Inspur (浪潮)",
    47488: "Supermicro",
    49871: "OpenBMC",
    53246: "Sugon / 曙光",
}

_SENSOR_TYPE_MAP: dict[int, tuple[str, str]] = {
    0x01: ("Temperature", "温度"),
    0x02: ("Voltage", "电压"),
    0x03: ("Current", "电流"),
    0x04: ("Fan", "风扇"),
    0x05: ("Security", "机箱防盗"),
    0x07: ("Processor", "处理器"),
    0x08: ("Power", "电源模块"),
    0x09: ("Power", "电源单元"),
    0x0B: ("Power", "功耗"),
    0x0C: ("Memory", "内存"),
    0x0D: ("Drive", "硬盘槽位"),
    0x0F: ("System", "系统固件"),
    0x10: ("Log", "事件日志"),
    0x12: ("System", "系统事件"),
    0x13: ("System", "严重中断"),
    0x14: ("Button", "物理按键"),
    0x1D: ("Boot", "系统启动"),
    0x20: ("OS", "操作系统"),
    0x22: ("Power", "ACPI 电源状态"),
    0x23: ("Watchdog", "看门狗"),
    0x25: ("Entity", "硬件在位"),
    0x28: ("System", "管理子系统健康"),
    0x29: ("Battery", "电池"),
}

_SENSOR_UNITS: dict[int, str] = {
    0: "",
    1: "°C",
    2: "°F",
    3: "K",
    4: "V",
    5: "A",
    6: "W",
    7: "J",
    8: "C",
    9: "VA",
    10: "Nits",
    11: "lm",
    12: "lx",
    13: "cd",
    14: "kPa",
    15: "PSI",
    16: "N",
    17: "CFM",
    18: "RPM",
    19: "Hz",
    20: "us",
    21: "ms",
    22: "s",
    23: "min",
    24: "hr",
    25: "days",
    26: "weeks",
    27: "mil",
    28: "in",
    29: "ft",
    65: "bits",
    66: "B",
    67: "KB",
    68: "MB",
    69: "GB",
    70: "words",
    71: "dwords",
    72: "qwords",
    73: "lines",
    74: "hits",
    75: "misses",
    76: "retries",
    77: "resets",
    78: "overruns",
    79: "underruns",
    80: "collisions",
    81: "packets",
    82: "messages",
    83: "chars",
    84: "errors",
    85: "corr err",
    86: "uncorr err",
}


class IpmiError(RuntimeError):
    """IPMI / Redfish 协议与通信错误。"""


# ── 工具与协议编解码辅助函数 ──


def _twos_comp(val: int, bits: int) -> int:
    if val & (1 << (bits - 1)):
        return val - (1 << bits)
    return val


def _ipmi_checksum(data: bytes) -> int:
    return (-sum(data)) & 0xFF


def _decode_sdr_text(type_len: int, raw: bytes) -> str:
    """解码 IPMI SDR / FRU 类型-长度编码字符串（ASCII / 6-bit packed / BCD+）。"""
    encoding = (type_len >> 6) & 0x03
    length = type_len & 0x3F
    buf = raw[:length]
    if not buf:
        return ""
    if encoding == 0x03:  # 8-bit ASCII + Latin1
        return buf.decode("latin-1", errors="replace").strip("\x00 ").strip()
    if encoding == 0x02:  # 6-bit packed ASCII
        out = []
        acc = 0
        bits = 0
        for b in buf:
            acc |= b << bits
            bits += 8
            while bits >= 6:
                out.append(chr((acc & 0x3F) + 0x20))
                acc >>= 6
                bits -= 6
        return "".join(out).strip()
    if encoding == 0x01:  # BCD plus
        tbl = "0123456789 -.:,_"
        out = []
        for b in buf:
            out.append(tbl[(b >> 4) & 0x0F])
            out.append(tbl[b & 0x0F])
        return "".join(out).strip()
    return buf.hex().upper()


def _apply_sdr_formula(raw_x: int, rec: dict[str, Any]) -> Optional[float]:
    """按 IPMI v2.0 §36.3 完整传感器线性/非线性公式换算读数。"""
    fmt = rec.get("analog_format", 0)
    if fmt == 0:
        x = raw_x & 0xFF
    elif fmt == 1:
        x = (raw_x - 255) if (raw_x & 0x80) else raw_x
    elif fmt == 2:
        x = _twos_comp(raw_x & 0xFF, 8)
    else:
        return None

    m = rec.get("m", 1)
    b = rec.get("b", 0)
    k1 = rec.get("k1", 0)
    k2 = rec.get("k2", 0)
    lin = rec.get("linearization", 0)

    val = (m * x + b * (10.0 ** k1)) * (10.0 ** k2)
    try:
        if lin == 0:
            pass
        elif lin == 1:
            val = math.log(val) if val > 0 else val
        elif lin == 2:
            val = math.log10(val) if val > 0 else val
        elif lin == 3:
            val = math.log2(val) if val > 0 else val
        elif lin == 4:
            val = math.exp(val)
        elif lin == 5:
            val = 10.0 ** val
        elif lin == 6:
            val = 2.0 ** val
        elif lin == 7:
            val = (1.0 / val) if val != 0 else 0.0
        elif lin == 8:
            val = val * val
        elif lin == 9:
            val = val ** 3
        elif lin == 10:
            val = math.sqrt(val) if val >= 0 else 0.0
        elif lin == 11:
            val = math.copysign(abs(val) ** (1.0 / 3.0), val)
    except Exception:
        pass
    return round(val, 2)


def parse_sdr_record(raw: bytes) -> Optional[dict[str, Any]]:
    """解析单条 IPMI SDR 记录（支持 Full Sensor 0x01 与 Compact Sensor 0x02）。"""
    if len(raw) < 5:
        return None
    rec_id, sdr_ver, rec_type, rec_len = struct.unpack_from("<HBBB", raw, 0)
    body = raw[5 : 5 + rec_len]
    if rec_type == 0x01 and len(body) >= 43:
        # Full Sensor Record (IPMI v2.0 Table 43-1)
        sensor_num = body[2]
        sensor_type = body[7]
        reading_type = body[8]
        unit1 = body[15]
        unit2 = body[16]
        analog_format = (unit1 >> 6) & 0x03
        pct_flag = bool(unit1 & 0x01)
        linearization = body[18] & 0x7F

        m_lsb = body[19]
        m_msb_tol = body[20]
        b_lsb = body[21]
        b_msb_acc = body[22]
        exp_byte = body[24]

        m = _twos_comp(((m_msb_tol & 0xC0) << 2) | m_lsb, 10)
        b = _twos_comp(((b_msb_acc & 0xC0) << 2) | b_lsb, 10)
        k1 = _twos_comp(exp_byte & 0x0F, 4)
        k2 = _twos_comp((exp_byte >> 4) & 0x0F, 4)

        # 阈值（仅当 threshold reading_type == 0x01 时有效）
        unr_raw, ucr_raw, unc_raw = body[31], body[32], body[33]
        lnr_raw, lcr_raw, lnc_raw = body[34], body[35], body[36]
        # Readable threshold mask 在 body[13]（低 6 位: LNC, LCR, LNR, UNC, UCR, UNR）
        thresh_mask = body[13] & 0x3F

        name = _decode_sdr_text(body[42], body[43:]) or f"Sensor #{sensor_num}"
        cat_en, cat_zh = _SENSOR_TYPE_MAP.get(sensor_type, ("Other", "其他"))
        unit = "%" if (pct_flag and unit2 == 0) else _SENSOR_UNITS.get(unit2, "")
        rec: dict[str, Any] = {
            "record_id": rec_id,
            "record_type": "full",
            "sensor_num": sensor_num,
            "sensor_type": sensor_type,
            "reading_type": reading_type,
            "category": cat_en,
            "category_zh": cat_zh,
            "name": name,
            "unit": unit,
            "analog_format": analog_format,
            "linearization": linearization,
            "m": m,
            "b": b,
            "k1": k1,
            "k2": k2,
            "thresholds_raw": {
                "lnc": lnc_raw if (thresh_mask & 0x01) else None,
                "lcr": lcr_raw if (thresh_mask & 0x02) else None,
                "lnr": lnr_raw if (thresh_mask & 0x04) else None,
                "unc": unc_raw if (thresh_mask & 0x08) else None,
                "ucr": ucr_raw if (thresh_mask & 0x10) else None,
                "unr": unr_raw if (thresh_mask & 0x20) else None,
            },
        }
        # 换算阈值
        if reading_type == 0x01 and analog_format != 3:
            rec["thresholds"] = {
                k: _apply_sdr_formula(v, rec) if v is not None else None
                for k, v in rec["thresholds_raw"].items()
            }
        else:
            rec["thresholds"] = {}
        return rec

    if rec_type == 0x02 and len(body) >= 27:
        # Compact Sensor Record (IPMI v2.0 Table 43-2)
        sensor_num = body[2]
        sensor_type = body[7]
        reading_type = body[8]
        name = _decode_sdr_text(body[26], body[27:]) or f"Sensor #{sensor_num}"
        cat_en, cat_zh = _SENSOR_TYPE_MAP.get(sensor_type, ("Other", "其他"))
        return {
            "record_id": rec_id,
            "record_type": "compact",
            "sensor_num": sensor_num,
            "sensor_type": sensor_type,
            "reading_type": reading_type,
            "category": cat_en,
            "category_zh": cat_zh,
            "name": name,
            "unit": "",
            "analog_format": 3,
            "thresholds": {},
        }
    return None


def parse_fru_data(raw: bytes) -> dict[str, str]:
    """解析 IPMI Platform Management FRU 1.0 二进制区域（Chassis / Board / Product）。"""
    info: dict[str, str] = {}
    if len(raw) < 8 or (raw[0] & 0x0F) != 0x01:
        return info

    def _read_fields(area_offset: int, skip_header: int, keys: list[str]) -> None:
        pos = area_offset + skip_header
        if area_offset <= 0 or area_offset + 2 >= len(raw):
            return
        area_len = raw[area_offset + 1] * 8
        end = min(len(raw), area_offset + area_len)
        for key in keys:
            if pos >= end:
                break
            tl = raw[pos]
            if tl == 0xC1:  # End-of-fields sentinel
                break
            flen = tl & 0x3F
            val = _decode_sdr_text(tl, raw[pos + 1 : pos + 1 + flen])
            if val:
                info[key] = val
            pos += 1 + flen

    chassis_off = raw[2] * 8
    board_off = raw[3] * 8
    product_off = raw[4] * 8

    if chassis_off:
        _read_fields(chassis_off, 3, ["chassis_part", "chassis_serial"])
    if board_off:
        _read_fields(board_off, 6, ["board_mfg", "board_product", "board_serial", "board_part"])
    if product_off:
        _read_fields(
            product_off,
            3,
            ["product_mfg", "product_name", "product_part", "product_version", "product_serial", "asset_tag"],
        )
    return info


def parse_sel_record(raw: bytes) -> Optional[dict[str, Any]]:
    """解析单条 16 字节 IPMI SEL 日志记录。"""
    if len(raw) < 16:
        return None
    rec_id, rec_type = struct.unpack_from("<HB", raw, 0)
    if rec_type == 0x02:
        ts, gen_id, evm_rev, sensor_type, sensor_num, ev_dir_type, d1, d2, d3 = struct.unpack_from(
            "<IHBBBBBBB", raw, 3
        )
        if ts and ts != 0xFFFFFFFF:
            try:
                ts_str = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                ts_str = str(ts)
        else:
            ts_str = "Pre-Init"
        deasserted = bool(ev_dir_type & 0x80)
        ev_type = ev_dir_type & 0x7F
        offset = d1 & 0x0F
        cat_en, cat_zh = _SENSOR_TYPE_MAP.get(sensor_type, ("System", f"类型 0x{sensor_type:02X}"))
        severity = "ok" if deasserted else "info"
        desc = f"事件码 0x{ev_type:02X} / Offset {offset} (Data: {d1:02X} {d2:02X} {d3:02X})"
        if ev_type == 0x01:
            thresh_desc = {
                0: "低于下限非严重阈值 (LNC)",
                2: "低于下限严重阈值 (LCR)",
                4: "低于下限不可恢复阈值 (LNR)",
                7: "超过上限非严重阈值 (UNC)",
                9: "超过上限严重阈值 (UCR)",
                11: "超过上限不可恢复阈值 (UNR)",
            }.get(offset, f"阈值告警 (Offset {offset})")
            desc = thresh_desc
            if not deasserted:
                severity = "error" if offset in (2, 4, 9, 11) else "warn"
        elif sensor_type == 0x08 and not deasserted:
            ps_desc = {0: "电源在位", 1: "电源故障", 2: "预测性故障", 3: "交流输入丢失 (AC Lost)"}.get(offset)
            if ps_desc:
                desc = ps_desc
                severity = "error" if offset in (1, 3) else ("warn" if offset == 2 else "ok")
        elif sensor_type == 0x0C and not deasserted:
            mem_desc = {0: "可纠正 ECC 错误", 1: "不可纠正 ECC 错误"}.get(offset)
            if mem_desc:
                desc = mem_desc
                severity = "error" if offset == 1 else "warn"
        return {
            "id": rec_id,
            "timestamp": ts_str,
            "sensor": f"{cat_zh} #{sensor_num}",
            "category": cat_en,
            "direction": "恢复" if deasserted else "触发",
            "message": desc,
            "severity": severity,
        }
    return {
        "id": rec_id,
        "timestamp": "-",
        "sensor": f"OEM (0x{rec_type:02X})",
        "category": "OEM",
        "direction": "记录",
        "message": raw[3:16].hex(" ").upper(),
        "severity": "info",
    }


def probe_ipmi_endpoint(
    host: str,
    port: int = 623,
    *,
    redfish_port: int = 443,
    transport: str = "auto",
    timeout: float = 2.5,
) -> dict[str, Any]:
    """探测 IPMI/BMC 端点连通性：优先发送标准 RMCP ASF Presence Ping (UDP 623)，不可达时按需回退 Redfish HTTPS TCP 探活。"""
    t0 = time.perf_counter()
    udp_err = ""
    if transport in ("auto", "ipmi2"):
        tag = int(time.time() * 1000) & 0x7F or 1
        ping_pkt = struct.pack("!BBBBIBBBB", RMCP_VERSION_1, 0x00, 0x01, RMCP_CLASS_ASF, ASF_IANA, 0x80, tag, 0x00, 0x00)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(min(timeout, 2.0))
        try:
            sock.sendto(ping_pkt, (host, int(port)))
            resp, _ = sock.recvfrom(256)
            rtt = round((time.perf_counter() - t0) * 1000.0, 1)
            if len(resp) >= 12 and resp[0] == RMCP_VERSION_1 and resp[3] == RMCP_CLASS_ASF and resp[8] == 0x40:
                ipmi_supported = bool(len(resp) >= 21 and (resp[20] & 0x80))
                iana = struct.unpack_from("!I", resp, 12)[0] if len(resp) >= 16 else 0
                return {
                    "reachable": True,
                    "latency_ms": rtt,
                    "transport": "ipmi2",
                    "ipmi_supported": ipmi_supported,
                    "vendor": _IANA_VENDORS.get(iana, ""),
                    "error": "",
                }
        except Exception as exc:
            udp_err = str(exc)
        finally:
            try:
                sock.close()
            except Exception:
                pass

    if transport in ("auto", "redfish"):
        t1 = time.perf_counter()
        try:
            with socket.create_connection((host, int(redfish_port or 443)), timeout=timeout):
                rtt = round((time.perf_counter() - t1) * 1000.0, 1)
                return {
                    "reachable": True,
                    "latency_ms": rtt,
                    "transport": "redfish",
                    "ipmi_supported": False,
                    "vendor": "",
                    "error": "",
                }
        except Exception as exc:
            err = f"UDP:{port} ({udp_err or '超时'}) / HTTPS:{redfish_port} ({exc})" if udp_err else str(exc)
            return {"reachable": False, "latency_ms": None, "transport": "", "error": err}

    return {"reachable": False, "latency_ms": None, "transport": "", "error": udp_err or "UDP 623 无响应"}


def build_bmc_web_url(host_item: dict[str, Any]) -> str:
    opts = host_item.get("ipmi_options") or {}
    custom = str(opts.get("web_url") or "").strip()
    if custom:
        if "://" not in custom:
            return f"https://{custom}"
        return custom
    host = str(host_item.get("host") or "").strip()
    rport = int(opts.get("redfish_port") or 443)
    if rport and rport != 443:
        return f"https://{host}:{rport}"
    return f"https://{host}"


def build_ipmitool_command(host_item: dict[str, Any], subcmd: str = "chassis status") -> str:
    host = str(host_item.get("host") or "").strip()
    port = int(host_item.get("port") or 623)
    user = str(host_item.get("username") or "").strip()
    opts = host_item.get("ipmi_options") or {}
    suite = str(opts.get("cipher_suite") or "auto").strip()
    parts = ["ipmitool", "-I", "lanplus", "-H", host]
    if port != 623:
        parts.extend(["-p", str(port)])
    if suite in ("1", "3", "17"):
        parts.extend(["-C", suite])
    if user:
        parts.extend(["-U", user])
    parts.append("-P '<password>'")
    return " ".join(shlex.quote(p) if p != "-P '<password>'" else p for p in parts) + f" {subcmd}"


# ── 纯 Python IPMI 2.0 RMCP+ 协议客户端 ──


class Ipmi2RmcpClient:
    """纯 Python IPMI v2.0 over LAN (RMCP+ / RAKP / AES-CBC-128 / SOL) 客户端。"""

    def __init__(
        self,
        host: str,
        port: int = 623,
        username: str = "",
        password: str = "",
        *,
        privilege: str = "admin",
        cipher_suite: str = "auto",
        timeout: float = 3.5,
    ) -> None:
        self.host = host.strip()
        self.port = int(port or 623)
        self.username = username.strip()
        self.password = password or ""
        self.privilege = PRIVILEGE_LEVELS.get((privilege or "admin").lower().strip(), 0x04)
        self.cipher_suite_pref = str(cipher_suite or "auto").strip()
        self.timeout = max(1.0, float(timeout))

        self._lock = threading.RLock()
        self._sock: Optional[socket.socket] = None
        self._connected = False
        self._sid_m: int = 0
        self._sid_c: int = 0
        self._tx_seq: int = 0
        self._rq_seq: int = 0
        self._msg_tag: int = 0

        self._suite_id: int = 3
        self._auth_alg: int = AUTH_ALG_SHA1
        self._integ_alg: int = INTEG_ALG_SHA1_96
        self._conf_alg: int = CONF_ALG_AES_CBC_128
        self._sik: bytes = b""
        self._k1: bytes = b""
        self._k2: bytes = b""
        self.bmc_guid: str = ""

        # SOL 状态
        self._sol_active = False
        self._sol_tx_seq: int = 1
        self._sol_pending_rx_sol: list[bytes] = []

    @property
    def connected(self) -> bool:
        return self._connected and self._sock is not None

    @property
    def suite_label(self) -> str:
        return CIPHER_SUITES.get(self._suite_id, (0, 0, 0, f"Suite {self._suite_id}"))[3]

    def _next_tag(self) -> int:
        self._msg_tag = (self._msg_tag + 1) & 0xFF
        if self._msg_tag == 0:
            self._msg_tag = 1
        return self._msg_tag

    def _next_tx_seq(self) -> int:
        self._tx_seq = (self._tx_seq + 1) & 0xFFFFFFFF
        if self._tx_seq == 0:
            self._tx_seq = 1
        return self._tx_seq

    def _next_rq_seq(self) -> int:
        self._rq_seq = (self._rq_seq + 1) & 0x3F
        return self._rq_seq

    def _hmac(self, key: bytes, msg: bytes) -> bytes:
        alg = hashlib.sha256 if self._auth_alg == AUTH_ALG_SHA256 else hashlib.sha1
        return hmac.new(key, msg, alg).digest()

    def _icv_len(self) -> int:
        return 16 if self._integ_alg == INTEG_ALG_SHA256_128 else 12

    def _integ_hmac(self, msg: bytes) -> bytes:
        alg = hashlib.sha256 if self._integ_alg == INTEG_ALG_SHA256_128 else hashlib.sha1
        return hmac.new(self._k1, msg, alg).digest()[: self._icv_len()]

    def _wrap_rmcp_unauth(self, payload_type: int, payload: bytes) -> bytes:
        rmcp_hdr = struct.pack("!BBBB", RMCP_VERSION_1, 0x00, 0xFF, RMCP_CLASS_IPMI)
        sess_hdr = struct.pack("<BBIIH", AUTH_TYPE_RMCPPLUS, payload_type & 0x3F, 0, 0, len(payload))
        return rmcp_hdr + sess_hdr + payload

    def _wrap_rmcp_session(self, payload_type: int, inner: bytes) -> bytes:
        encrypted = self._conf_alg == CONF_ALG_AES_CBC_128
        if encrypted:
            pad_len = (16 - ((len(inner) + 1) % 16)) % 16
            pad_bytes = bytes(range(1, pad_len + 1))
            iv = os.urandom(16)
            enc = Cipher(algorithms.AES(self._k2[:16]), modes.CBC(iv)).encryptor()
            body = iv + enc.update(inner + pad_bytes + bytes([pad_len])) + enc.finalize()
        else:
            body = inner

        ptype_byte = (payload_type & 0x3F) | 0x40 | (0x80 if encrypted else 0x00)
        seq = self._next_tx_seq()
        sess_hdr = struct.pack("<BBIIH", AUTH_TYPE_RMCPPLUS, ptype_byte, self._sid_c, seq, len(body))
        auth_base = sess_hdr + body
        ipad_len = (4 - ((len(auth_base) + 2) % 4)) % 4
        trailer = (b"\xFF" * ipad_len) + bytes([ipad_len, 0x07])
        icv = self._integ_hmac(auth_base + trailer)
        rmcp_hdr = struct.pack("!BBBB", RMCP_VERSION_1, 0x00, 0xFF, RMCP_CLASS_IPMI)
        return rmcp_hdr + auth_base + trailer + icv

    def _unwrap_rmcp_packet(self, data: bytes) -> tuple[int, int, int, bytes]:
        """解析收到的 RMCP+ UDP 包，返回 (payload_type, sid, seq, decrypted_payload)。"""
        if len(data) < 16 or data[0] != RMCP_VERSION_1 or data[3] != RMCP_CLASS_IPMI:
            raise IpmiError("收到非标准 RMCP/IPMI 响应包")
        auth_type, ptype_raw, sid, seq, plen = struct.unpack_from("<BBIIH", data, 4)
        if auth_type != AUTH_TYPE_RMCPPLUS:
            raise IpmiError(f"BMC 返回了不支持的会话格式: 0x{auth_type:02X}")
        is_enc = bool(ptype_raw & 0x80)
        is_auth = bool(ptype_raw & 0x40)
        ptype = ptype_raw & 0x3F
        pstart = 16
        pend = pstart + plen
        if pend > len(data):
            raise IpmiError("IPMI 响应载荷长度截断")
        raw_payload = data[pstart:pend]

        if is_auth and self._k1:
            icv_len = self._icv_len()
            if len(data) < pend + 2 + icv_len:
                raise IpmiError("IPMI 完整性校验尾截断")
            recv_icv = data[-icv_len:]
            calc_icv = self._integ_hmac(data[4:-icv_len])
            if not hmac.compare_digest(recv_icv, calc_icv):
                raise IpmiError("IPMI 响应完整性 HMAC 校验失败")

        if is_enc:
            if len(raw_payload) < 32 or (len(raw_payload) - 16) % 16 != 0:
                raise IpmiError("AES-CBC 载荷长度非法")
            iv = raw_payload[:16]
            dec = Cipher(algorithms.AES(self._k2[:16]), modes.CBC(iv)).decryptor()
            plain = dec.update(raw_payload[16:]) + dec.finalize()
            pad_len = plain[-1]
            if pad_len + 1 > len(plain):
                raise IpmiError("AES-CBC 解密填充字节异常")
            payload = plain[: len(plain) - 1 - pad_len]
        else:
            payload = raw_payload
        return ptype, sid, seq, payload

    def _send_recv_raw(self, pkt: bytes, expect_ptype: int, retries: int = 2) -> bytes:
        assert self._sock is not None
        last_exc: Optional[Exception] = None
        for _ in range(retries + 1):
            try:
                self._sock.sendto(pkt, (self.host, self.port))
                deadline = time.monotonic() + self.timeout
                while True:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise socket.timeout("IPMI UDP 响应超时")
                    self._sock.settimeout(rem)
                    raw, _ = self._sock.recvfrom(4096)
                    ptype, _sid, _seq, payload = self._unwrap_rmcp_packet(raw)
                    if ptype == PAYLOAD_SOL and expect_ptype != PAYLOAD_SOL:
                        self._sol_pending_rx_sol.append(payload)
                        continue
                    if ptype == expect_ptype:
                        return payload
            except Exception as exc:
                last_exc = exc
        raise IpmiError(f"IPMI 通信超时或失败: {last_exc}")

    def connect(self) -> None:
        """执行 RMCP+ Open Session -> RAKP 1/2/3/4 握手建连（支持自动多套件协商）。"""
        with self._lock:
            self.close()
            if self.cipher_suite_pref in ("17", "3", "1"):
                candidates = [int(self.cipher_suite_pref)]
            else:
                candidates = [17, 3, 1]

            last_error = ""
            for suite_id in candidates:
                try:
                    self._handshake_suite(suite_id)
                    self._connected = True
                    return
                except Exception as exc:
                    last_error = str(exc)
                    self._close_socket_only()
                    # 用户名密码明确错时不必再试其他套件
                    if "用户名或密码" in last_error or "权限级别" in last_error:
                        break
            raise IpmiError(last_error or "IPMI 2.0 RMCP+ 握手失败")

    def _handshake_suite(self, suite_id: int) -> None:
        auth_alg, integ_alg, conf_alg, _ = CIPHER_SUITES[suite_id]
        self._suite_id = suite_id
        self._auth_alg = auth_alg
        self._integ_alg = integ_alg
        self._conf_alg = conf_alg
        self._k1 = b""
        self._k2 = b""
        self._sik = b""
        self._tx_seq = 0
        self._rq_seq = 0

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(self.timeout)
        self._sock = sock

        # 1. RMCP+ Open Session Request
        self._sid_m = (int.from_bytes(os.urandom(4), "little") | 0x01010101) & 0x7FFFFFFF
        tag1 = self._next_tag()
        open_req = (
            struct.pack("<BBHI", tag1, self.privilege, 0, self._sid_m)
            + struct.pack("<BBBBBBBB", 0x00, 0x00, 0x00, 0x08, auth_alg, 0x00, 0x00, 0x00)
            + struct.pack("<BBBBBBBB", 0x01, 0x00, 0x00, 0x08, integ_alg, 0x00, 0x00, 0x00)
            + struct.pack("<BBBBBBBB", 0x02, 0x00, 0x00, 0x08, conf_alg, 0x00, 0x00, 0x00)
        )
        open_rsp = self._send_recv_raw(self._wrap_rmcp_unauth(PAYLOAD_OPEN_SESSION_REQ, open_req), PAYLOAD_OPEN_SESSION_RSP, retries=1)
        if len(open_rsp) < 12:
            raise IpmiError("Open Session 响应过短")
        st1 = open_rsp[1]
        if st1 != 0x00:
            raise IpmiError(f"Open Session 被拒绝 (Suite {suite_id}): {_RMCP_STATUS_NAMES.get(st1, f'0x{st1:02X}')}")
        self._sid_c = struct.unpack_from("<I", open_rsp, 8)[0]

        # 2. RAKP Message 1
        rm = os.urandom(16)
        uname = self.username.encode("utf-8")[:16]
        ulen = len(uname)
        # Bit 4 (0x10) = username-only lookup（与 ipmitool 默认行为一致）
        role_m = 0x10 | (self.privilege & 0x0F)
        tag2 = self._next_tag()
        rakp1 = (
            bytes([tag2, 0x00, 0x00, 0x00])
            + struct.pack("<I", self._sid_c)
            + rm
            + bytes([role_m, 0x00, 0x00, ulen])
            + uname
        )
        rakp2 = self._send_recv_raw(self._wrap_rmcp_unauth(PAYLOAD_RAKP_1, rakp1), PAYLOAD_RAKP_2, retries=1)
        if len(rakp2) < 40:
            raise IpmiError("RAKP Message 2 响应过短")
        st2 = rakp2[1]
        if st2 != 0x00:
            raise IpmiError(f"RAKP 认证失败: {_RMCP_STATUS_NAMES.get(st2, f'0x{st2:02X}')}")
        rc = rakp2[8:24]
        guid_c = rakp2[24:40]
        bmc_auth = rakp2[40:]
        self.bmc_guid = guid_c.hex()

        kuid = self.password.encode("utf-8")[:20]
        rakp2_hmac_in = (
            struct.pack("<II", self._sid_m, self._sid_c)
            + rm
            + rc
            + guid_c
            + bytes([role_m, ulen])
            + uname
        )
        expected_bmc_auth = self._hmac(kuid, rakp2_hmac_in)
        if not hmac.compare_digest(bmc_auth, expected_bmc_auth):
            raise IpmiError("无效用户名或密码（RAKP2 密钥交换校验不匹配）")

        # 派生会话密钥 SIK / K1 / K2
        sik_in = rm + rc + bytes([role_m, ulen]) + uname
        self._sik = self._hmac(kuid, sik_in)
        self._k1 = self._hmac(self._sik, b"\x01" * 20)
        self._k2 = self._hmac(self._sik, b"\x02" * 20)

        # 3. RAKP Message 3
        tag3 = self._next_tag()
        rakp3_hmac_in = rc + struct.pack("<I", self._sid_m) + bytes([role_m, ulen]) + uname
        rakp3_auth = self._hmac(kuid, rakp3_hmac_in)
        rakp3 = bytes([tag3, 0x00, 0x00, 0x00]) + struct.pack("<I", self._sid_c) + rakp3_auth
        rakp4 = self._send_recv_raw(self._wrap_rmcp_unauth(PAYLOAD_RAKP_3, rakp3), PAYLOAD_RAKP_4, retries=1)
        if len(rakp4) < 8:
            raise IpmiError("RAKP Message 4 响应过短")
        st4 = rakp4[1]
        if st4 != 0x00:
            raise IpmiError(f"RAKP4 确认失败: {_RMCP_STATUS_NAMES.get(st4, f'0x{st4:02X}')}")
        icv_len = self._icv_len()
        if len(rakp4) >= 8 + icv_len:
            expected_r4 = self._hmac(self._sik, rm + struct.pack("<I", self._sid_c) + guid_c)[:icv_len]
            if not hmac.compare_digest(rakp4[8 : 8 + icv_len], expected_r4):
                raise IpmiError("RAKP4 会话完整性校验失败")

    def ipmi_cmd(self, netfn: int, cmd: int, data: bytes = b"") -> bytes:
        """发送一条加密认证后的标准 IPMI 命令并返回响应数据（不含 Completion Code）。"""
        with self._lock:
            if not self.connected:
                raise IpmiError("IPMI 会话未连接")
            rs_addr = 0x20
            netfn_lun = (netfn << 2) & 0xFC
            chk1 = _ipmi_checksum(bytes([rs_addr, netfn_lun]))
            rq_addr = 0x81
            rq_seq = self._next_rq_seq()
            rq_seq_lun = (rq_seq << 2) & 0xFC
            body = bytes([rq_addr, rq_seq_lun, cmd]) + data
            chk2 = _ipmi_checksum(body)
            ipmi_msg = bytes([rs_addr, netfn_lun, chk1]) + body + bytes([chk2])

            pkt = self._wrap_rmcp_session(PAYLOAD_IPMI, ipmi_msg)
            resp = self._send_recv_raw(pkt, PAYLOAD_IPMI, retries=2)
            if len(resp) < 8:
                raise IpmiError(f"IPMI 命令 0x{netfn:02X}/0x{cmd:02X} 响应长度异常")
            cc = resp[6]
            if cc != 0x00:
                raise IpmiError(f"IPMI 命令 0x{netfn:02X}/0x{cmd:02X} 返回错误码 0x{cc:02X}")
            return resp[7:-1]

    # ── 高阶 IPMI 业务指令 ──

    def get_device_id(self) -> dict[str, Any]:
        d = self.ipmi_cmd(NETFN_APP, 0x01)
        if len(d) < 11:
            return {}
        dev_id = d[0]
        fw_maj = d[2] & 0x7F
        fw_min = ((d[3] >> 4) & 0x0F) * 10 + (d[3] & 0x0F)
        ipmi_ver = f"{d[4] & 0x0F}.{(d[4] >> 4) & 0x0F}"
        mfg_id = d[6] | (d[7] << 8) | (d[8] << 16)
        prod_id = struct.unpack_from("<H", d, 9)[0]
        return {
            "device_id": dev_id,
            "firmware_version": f"{fw_maj}.{fw_min:02d}",
            "ipmi_version": ipmi_ver,
            "manufacturer_id": mfg_id,
            "vendor": _IANA_VENDORS.get(mfg_id, f"IANA #{mfg_id}"),
            "product_id": f"0x{prod_id:04X}",
        }

    def get_chassis_status(self) -> dict[str, Any]:
        d = self.ipmi_cmd(NETFN_CHASSIS, 0x01)
        if len(d) < 3:
            return {"power_on": False, "power_state": "Unknown"}
        cur = d[0]
        last_ev = d[1]
        misc = d[2]
        power_on = bool(cur & 0x01)
        restore_map = {0: "保持关机", 1: "恢复断电前状态", 2: "自动开机", 3: "未知"}
        id_state_map = {0: "关闭", 1: "临时闪烁", 2: "常亮", 3: "保留"}
        return {
            "power_on": power_on,
            "power_state": "On" if power_on else "Off",
            "power_overload": bool(cur & 0x02),
            "power_fault": bool(cur & 0x08),
            "restore_policy": restore_map.get((cur >> 5) & 0x03, "未知"),
            "last_power_event": f"0x{last_ev:02X}",
            "drive_fault": bool(misc & 0x04),
            "cooling_fault": bool(misc & 0x08),
            "identify_supported": bool(misc & 0x40),
            "identify_state": id_state_map.get((misc >> 4) & 0x03, "关闭") if (misc & 0x40) else "不支持",
        }

    def chassis_control(self, action: str) -> str:
        act = (action or "").lower().strip()
        if act not in POWER_ACTIONS:
            raise IpmiError(f"不支持的电源动作: {action}")
        code, _, label = POWER_ACTIONS[act]
        self.ipmi_cmd(NETFN_CHASSIS, 0x02, bytes([code]))
        return f"已发送电源指令：{label}"

    def chassis_identify(self, interval_sec: int = 15, force_on: bool = False) -> str:
        if force_on:
            self.ipmi_cmd(NETFN_CHASSIS, 0x04, bytes([0x00, 0x01]))
            return "已开启机箱 UID 定位灯（常亮）"
        sec = max(0, min(255, int(interval_sec)))
        self.ipmi_cmd(NETFN_CHASSIS, 0x04, bytes([sec]))
        return "已关闭机箱 UID 定位灯" if sec == 0 else f"已触发机箱 UID 定位灯闪烁 ({sec} 秒)"

    def get_boot_options(self) -> dict[str, Any]:
        try:
            d = self.ipmi_cmd(NETFN_CHASSIS, 0x09, bytes([0x05, 0x00, 0x00]))
            if len(d) >= 4:
                b1, b2 = d[2], d[3]
                valid = bool(b1 & 0x80)
                persistent = bool(b1 & 0x40)
                efi = bool(b1 & 0x20)
                dev_code = b2 & 0x3C
                dev_key = _BOOT_CODE_TO_KEY.get(dev_code, "none") if valid else "none"
                return {
                    "device": dev_key,
                    "label": BOOT_DEVICES.get(dev_key, (0, "", "默认"))[2],
                    "persistent": persistent,
                    "efi": efi,
                    "valid": valid,
                }
        except Exception:
            pass
        return {"device": "none", "label": "默认引导顺序", "persistent": False, "efi": False, "valid": False}

    def set_boot_device(self, device: str, *, persistent: bool = False, efi: bool = False) -> str:
        dev = (device or "none").lower().strip()
        if dev not in BOOT_DEVICES:
            raise IpmiError(f"不支持的引导设备: {device}")
        dev_code, _, label = BOOT_DEVICES[dev]
        b1 = (0x80 if dev != "none" else 0x00) | (0x40 if persistent else 0x00) | (0x20 if efi else 0x00)
        self.ipmi_cmd(NETFN_CHASSIS, 0x08, bytes([0x05, b1, dev_code, 0x00, 0x00, 0x00]))
        scope = "持久生效" if persistent else "仅下次重启生效"
        return f"已设置引导设备：{label}（{scope}）"

    def get_lan_info(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for ch in (1, 8, 0x0E):
            try:
                ip_d = self.ipmi_cmd(NETFN_TRANSPORT, 0x02, bytes([ch, 0x03, 0x00, 0x00]))
                if len(ip_d) >= 5:
                    out["channel"] = str(ch)
                    out["ip"] = ".".join(str(b) for b in ip_d[1:5])
                    try:
                        src_d = self.ipmi_cmd(NETFN_TRANSPORT, 0x02, bytes([ch, 0x04, 0x00, 0x00]))
                        if len(src_d) >= 2:
                            out["ip_source"] = {1: "静态 IP", 2: "DHCP", 3: "BIOS", 4: "其他"}.get(src_d[1] & 0x0F, "未知")
                    except Exception:
                        pass
                    try:
                        mac_d = self.ipmi_cmd(NETFN_TRANSPORT, 0x02, bytes([ch, 0x05, 0x00, 0x00]))
                        if len(mac_d) >= 7:
                            out["mac"] = ":".join(f"{b:02X}" for b in mac_d[1:7])
                    except Exception:
                        pass
                    try:
                        mask_d = self.ipmi_cmd(NETFN_TRANSPORT, 0x02, bytes([ch, 0x06, 0x00, 0x00]))
                        if len(mask_d) >= 5:
                            out["netmask"] = ".".join(str(b) for b in mask_d[1:5])
                    except Exception:
                        pass
                    try:
                        gw_d = self.ipmi_cmd(NETFN_TRANSPORT, 0x02, bytes([ch, 0x0C, 0x00, 0x00]))
                        if len(gw_d) >= 5:
                            out["gateway"] = ".".join(str(b) for b in gw_d[1:5])
                    except Exception:
                        pass
                    break
            except Exception:
                continue
        return out

    def get_fru_info(self, fru_id: int = 0) -> dict[str, str]:
        try:
            area_d = self.ipmi_cmd(NETFN_STORAGE, 0x10, bytes([fru_id]))
            if len(area_d) < 2:
                return {}
            total = min(1024, struct.unpack_from("<H", area_d, 0)[0])
            if total <= 0:
                return {}
            buf = bytearray()
            offset = 0
            while offset < total:
                chunk_len = min(16, total - offset)
                rd = self.ipmi_cmd(NETFN_STORAGE, 0x11, struct.pack("<BHB", fru_id, offset, chunk_len))
                if len(rd) < 2:
                    break
                got = rd[0]
                if got <= 0:
                    break
                buf.extend(rd[1 : 1 + got])
                offset += got
            return parse_fru_data(bytes(buf))
        except Exception:
            return {}

    def get_sensors(self, max_records: int = 160) -> list[dict[str, Any]]:
        """遍历 SDR 仓库并逐项读取实时传感数值与健康告警状态。"""
        sensors: list[dict[str, Any]] = []
        try:
            resv_d = self.ipmi_cmd(NETFN_STORAGE, 0x22)
            resv_id = struct.unpack_from("<H", resv_d, 0)[0] if len(resv_d) >= 2 else 0
        except Exception:
            resv_id = 0

        rec_id = 0x0000
        seen: set[int] = set()
        for _ in range(max_records):
            if rec_id == 0xFFFF or rec_id in seen:
                break
            seen.add(rec_id)
            try:
                # 先读取 5 字节头，再分片读完整个记录体（兼容 16-byte/32-byte 限制的 BMC）
                hdr_rsp = self.ipmi_cmd(NETFN_STORAGE, 0x23, struct.pack("<HHBB", resv_id, rec_id, 0, 5))
                if len(hdr_rsp) < 7:
                    break
                next_id = struct.unpack_from("<H", hdr_rsp, 0)[0]
                hdr = hdr_rsp[2:7]
                body_len = hdr[4]
                rec_type = hdr[3]
                if rec_type not in (0x01, 0x02):
                    rec_id = next_id
                    continue
                raw = bytearray(hdr)
                off = 5
                total = 5 + body_len
                while off < total:
                    want = min(16, total - off)
                    part = self.ipmi_cmd(NETFN_STORAGE, 0x23, struct.pack("<HHBB", resv_id, rec_id, off, want))
                    if len(part) <= 2:
                        break
                    raw.extend(part[2 : 2 + want])
                    off += len(part) - 2
                parsed = parse_sdr_record(bytes(raw))
                if parsed is not None:
                    reading = self._read_sensor_value(parsed)
                    sensors.append(reading)
                rec_id = next_id
            except Exception:
                break
        return sensors

    def _read_sensor_value(self, rec: dict[str, Any]) -> dict[str, Any]:
        snum = rec["sensor_num"]
        status = "na"
        val_display = "N/A"
        numeric_val: Optional[float] = None
        try:
            rd = self.ipmi_cmd(NETFN_SENSOR, 0x2D, bytes([snum]))
            if len(rd) >= 2:
                raw_val = rd[0]
                flags = rd[1]
                unavailable = bool(flags & 0x20) or not bool(flags & 0x40)
                if not unavailable:
                    if rec.get("reading_type") == 0x01 and rec.get("analog_format", 3) != 3:
                        numeric_val = _apply_sdr_formula(raw_val, rec)
                        if numeric_val is not None:
                            unit = rec.get("unit", "")
                            val_display = f"{numeric_val:g} {unit}".strip()
                            state_byte = rd[2] if len(rd) >= 3 else 0
                            if state_byte & 0x24:  # UNR / LNR
                                status = "critical"
                            elif state_byte & 0x12:  # UCR / LCR
                                status = "critical"
                            elif state_byte & 0x09:  # UNC / LNC
                                status = "warn"
                            else:
                                status = "ok"
                    else:
                        dstate = rd[2] if len(rd) >= 3 else 0
                        val_display = f"0x{dstate:02X}" if dstate else "正常"
                        status = "ok"
        except Exception:
            pass

        thresh = rec.get("thresholds") or {}
        t_parts = []
        if thresh.get("lcr") is not None:
            t_parts.append(f"下限 {thresh['lcr']:g}")
        if thresh.get("unc") is not None:
            t_parts.append(f"告警 {thresh['unc']:g}")
        if thresh.get("ucr") is not None:
            t_parts.append(f"严重 {thresh['ucr']:g}")
        return {
            "id": snum,
            "name": rec["name"],
            "category": rec["category"],
            "category_zh": rec["category_zh"],
            "value": numeric_val,
            "unit": rec.get("unit", ""),
            "display": val_display,
            "thresholds": " / ".join(t_parts) if t_parts else "-",
            "status": status,  # "ok" | "warn" | "critical" | "na"
        }

    def get_sel_entries(self, limit: int = 80) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        rec_id = 0x0000
        seen: set[int] = set()
        for _ in range(max(limit * 3, 240)):
            if rec_id == 0xFFFF or rec_id in seen:
                break
            seen.add(rec_id)
            try:
                rsp = self.ipmi_cmd(NETFN_STORAGE, 0x43, struct.pack("<HHBB", 0, rec_id, 0, 0xFF))
                if len(rsp) < 18:
                    break
                next_id = struct.unpack_from("<H", rsp, 0)[0]
                parsed = parse_sel_record(rsp[2:18])
                if parsed is not None:
                    entries.append(parsed)
                rec_id = next_id
            except Exception:
                break
        # 最新事件排在最前面
        entries.reverse()
        return entries[:limit]

    def clear_sel(self) -> str:
        resv_d = self.ipmi_cmd(NETFN_STORAGE, 0x42)
        resv_id = struct.unpack_from("<H", resv_d, 0)[0] if len(resv_d) >= 2 else 0
        self.ipmi_cmd(NETFN_STORAGE, 0x47, struct.pack("<H", resv_id) + b"CLR\xAA")
        return "已发送清空 SEL 系统事件日志指令"

    # ── SOL (Serial-Over-LAN) Payload 0x01 ──

    def activate_sol(self) -> None:
        with self._lock:
            # App: Activate Payload (0x48): PayloadType=0x01(SOL), Instance=1, Aux=encrypt|auth(0xC0)
            aux_flags = 0xC0 if self._conf_alg == CONF_ALG_AES_CBC_128 else 0x40
            self.ipmi_cmd(NETFN_APP, 0x48, bytes([PAYLOAD_SOL, 0x01, aux_flags, 0x00, 0x00, 0x00]))
            self._sol_active = True
            self._sol_tx_seq = 1

    def deactivate_sol(self) -> None:
        with self._lock:
            if not self._sol_active:
                return
            self._sol_active = False
            try:
                self.ipmi_cmd(NETFN_APP, 0x49, bytes([PAYLOAD_SOL, 0x01, 0x00, 0x00, 0x00, 0x00]))
            except Exception:
                pass

    def send_sol_data(self, data: bytes, *, send_break: bool = False) -> None:
        """发送 SOL 字符数据或串口 Break 信号（自动按最大 32 字节分片）。"""
        with self._lock:
            if not self.connected or not self._sol_active or self._sock is None:
                return
            chunks = [data[i : i + 32] for i in range(0, len(data), 32)] if data else [b""]
            for chunk in chunks:
                seq = self._sol_tx_seq
                self._sol_tx_seq = (self._sol_tx_seq % 15) + 1
                op = 0x10 if send_break else 0x00  # Bit 4 = Generate Break
                sol_hdr = bytes([seq & 0x0F, 0x00, 0x00, op])
                pkt = self._wrap_rmcp_session(PAYLOAD_SOL, sol_hdr + chunk)
                self._sock.sendto(pkt, (self.host, self.port))

    def poll_sol_data(self, timeout: float = 0.12) -> bytes:
        """非阻塞轮询接收来自 BMC 的 SOL 输出并自动回发 ACK。"""
        out = bytearray()
        with self._lock:
            if self._sol_pending_rx_sol:
                pending = list(self._sol_pending_rx_sol)
                self._sol_pending_rx_sol.clear()
                for p in pending:
                    out.extend(self._handle_sol_rx(p))
            if not self.connected or not self._sol_active or self._sock is None:
                return bytes(out)
            try:
                self._sock.settimeout(timeout)
                raw, _ = self._sock.recvfrom(4096)
                ptype, _sid, _seq, payload = self._unwrap_rmcp_packet(raw)
                if ptype == PAYLOAD_SOL:
                    out.extend(self._handle_sol_rx(payload))
            except socket.timeout:
                pass
            except Exception:
                pass
        return bytes(out)

    def _handle_sol_rx(self, payload: bytes) -> bytes:
        if len(payload) < 4:
            return b""
        bmc_seq = payload[0] & 0x0F
        char_data = payload[4:]
        if bmc_seq != 0 and self._sock is not None:
            # 回发纯 ACK 包（tx_seq=0, ack_seq=bmc_seq, accepted=len(char_data), status=0）
            ack_hdr = bytes([0x00, bmc_seq, min(255, len(char_data)), 0x00])
            try:
                pkt = self._wrap_rmcp_session(PAYLOAD_SOL, ack_hdr)
                self._sock.sendto(pkt, (self.host, self.port))
            except Exception:
                pass
        return char_data

    def _close_socket_only(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            was_connected = self._connected
            if self._sol_active and was_connected:
                self.deactivate_sol()
            if was_connected and self._sid_c:
                try:
                    self.ipmi_cmd(NETFN_APP, 0x3C, struct.pack("<I", self._sid_c))
                except Exception:
                    pass
            self._connected = False
            self._sol_active = False
            self._close_socket_only()


# ── Redfish HTTPS REST 引擎（兼容现代 Dell iDRAC / HPE iLO / Supermicro / Huawei iBMC / OpenBMC） ──


class RedfishBmcClient:
    """基于标准 DMTF Redfish (/redfish/v1) HTTPS REST API 的 BMC 管理客户端。"""

    def __init__(
        self,
        host: str,
        port: int = 443,
        username: str = "",
        password: str = "",
        *,
        verify_tls: bool = False,
        timeout: float = 6.0,
    ) -> None:
        self.host = host.strip()
        self.port = int(port or 443)
        self.username = username.strip()
        self.password = password or ""
        self.verify_tls = bool(verify_tls)
        self.timeout = max(2.0, float(timeout))
        scheme = "http" if self.port in (80, 8000, 8080) else "https"
        self.base_url = f"{scheme}://{self.host}:{self.port}"
        self._client: Optional[httpx.Client] = None
        self._system_uri: str = ""
        self._chassis_uri: str = ""
        self._manager_uri: str = ""
        self._root_info: dict[str, Any] = {}

    @property
    def connected(self) -> bool:
        return self._client is not None and bool(self._root_info)

    def _ensure_client(self) -> httpx.Client:
        if self._client is None:
            auth = (self.username, self.password) if self.username else None
            self._client = httpx.Client(
                base_url=self.base_url,
                auth=auth,
                verify=self.verify_tls,
                timeout=self.timeout,
                headers={"Accept": "application/json"},
            )
        return self._client

    def _get(self, path: str) -> dict[str, Any]:
        c = self._ensure_client()
        resp = c.get(path)
        if resp.status_code in (401, 403):
            raise IpmiError(f"Redfish 认证失败 (HTTP {resp.status_code})，请检查用户名与密码")
        if resp.status_code >= 400:
            raise IpmiError(f"Redfish 请求失败 ({path}: HTTP {resp.status_code})")
        return resp.json() if resp.content else {}

    def _first_member(self, collection_uri: str) -> str:
        if not collection_uri:
            return ""
        try:
            col = self._get(collection_uri)
            members = col.get("Members") or []
            if members and isinstance(members[0], dict):
                return str(members[0].get("@odata.id") or "")
        except Exception:
            pass
        return ""

    def connect(self) -> None:
        self.close()
        root = self._get("/redfish/v1")
        if not isinstance(root, dict) or not (root.get("RedfishVersion") or root.get("Systems") or root.get("@odata.id")):
            raise IpmiError("目标端点未返回有效的 Redfish /redfish/v1 服务根")
        self._root_info = root
        self._system_uri = self._first_member((root.get("Systems") or {}).get("@odata.id") or "/redfish/v1/Systems")
        self._chassis_uri = self._first_member((root.get("Chassis") or {}).get("@odata.id") or "/redfish/v1/Chassis")
        self._manager_uri = self._first_member((root.get("Managers") or {}).get("@odata.id") or "/redfish/v1/Managers")

    def fetch_snapshot(self) -> dict[str, Any]:
        sys_data = self._get(self._system_uri) if self._system_uri else {}
        mgr_data = self._get(self._manager_uri) if self._manager_uri else {}

        power_state = str(sys_data.get("PowerState") or "Unknown")
        power_on = power_state.lower() == "on"
        boot = sys_data.get("Boot") or {}
        target_map = {v[1].lower(): k for k, v in BOOT_DEVICES.items()}
        boot_key = target_map.get(str(boot.get("BootSourceOverrideTarget") or "").lower(), "none")
        boot_enabled = str(boot.get("BootSourceOverrideEnabled") or "Disabled")

        device_info = {
            "firmware_version": str(mgr_data.get("FirmwareVersion") or sys_data.get("BiosVersion") or "-"),
            "ipmi_version": f"Redfish {self._root_info.get('RedfishVersion', '1.x')}",
            "vendor": str(sys_data.get("Manufacturer") or self._root_info.get("Vendor") or "Redfish BMC"),
            "product_id": str(sys_data.get("Model") or "-"),
        }
        fru_info = {
            "product_mfg": str(sys_data.get("Manufacturer") or ""),
            "product_name": str(sys_data.get("Model") or sys_data.get("Name") or ""),
            "product_serial": str(sys_data.get("SerialNumber") or ""),
            "product_version": str(sys_data.get("BiosVersion") or ""),
            "asset_tag": str(sys_data.get("AssetTag") or ""),
        }
        # 附加 CPU/内存概要
        mem_gib = ((sys_data.get("MemorySummary") or {}).get("TotalSystemMemoryGiB"))
        cpu_cnt = ((sys_data.get("ProcessorSummary") or {}).get("Count"))
        cpu_model = ((sys_data.get("ProcessorSummary") or {}).get("Model") or "")
        if cpu_model or cpu_cnt:
            fru_info["board_product"] = f"{cpu_cnt}× {cpu_model}".strip("× ")
        if mem_gib:
            fru_info["board_part"] = f"内存 {mem_gib} GiB"

        led_raw = str(sys_data.get("IndicatorLED") or "")
        loc_active = sys_data.get("LocationIndicatorActive")
        led_state = "常亮" if (loc_active is True or led_raw.lower() in ("lit", "blinking")) else "关闭"
        chassis = {
            "power_on": power_on,
            "power_state": power_state,
            "identify_supported": True,
            "identify_state": led_state,
            "power_fault": ((sys_data.get("Status") or {}).get("Health") or "").lower() == "critical",
            "cooling_fault": False,
            "drive_fault": False,
            "restore_policy": str(sys_data.get("PowerRestorePolicy") or "-"),
        }
        boot_info = {
            "device": boot_key,
            "label": BOOT_DEVICES.get(boot_key, (0, "", "默认"))[2],
            "persistent": boot_enabled.lower() == "continuous",
            "efi": str(boot.get("BootSourceOverrideMode") or "").upper() == "UEFI",
            "valid": boot_enabled.lower() != "disabled",
        }

        lan_info = self._fetch_lan_info(mgr_data)
        sensors = self._fetch_sensors()
        sel = self._fetch_sel(mgr_data)
        return {
            "device": device_info,
            "chassis": chassis,
            "boot": boot_info,
            "fru": {k: v for k, v in fru_info.items() if v},
            "lan": lan_info,
            "sensors": sensors,
            "sel": sel,
        }

    def _fetch_lan_info(self, mgr_data: dict[str, Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        eth_col = (mgr_data.get("EthernetInterfaces") or {}).get("@odata.id")
        if not eth_col:
            return out
        first = self._first_member(eth_col)
        if not first:
            return out
        try:
            eth = self._get(first)
            if eth.get("MACAddress"):
                out["mac"] = str(eth["MACAddress"])
            ipv4s = eth.get("IPv4Addresses") or []
            if ipv4s and isinstance(ipv4s[0], dict):
                if ipv4s[0].get("Address"):
                    out["ip"] = str(ipv4s[0]["Address"])
                if ipv4s[0].get("SubnetMask"):
                    out["netmask"] = str(ipv4s[0]["SubnetMask"])
                if ipv4s[0].get("Gateway"):
                    out["gateway"] = str(ipv4s[0]["Gateway"])
                if ipv4s[0].get("AddressOrigin"):
                    out["ip_source"] = str(ipv4s[0]["AddressOrigin"])
        except Exception:
            pass
        return out

    @staticmethod
    def _rf_health_to_status(status_obj: Optional[dict[str, Any]]) -> str:
        if not isinstance(status_obj, dict):
            return "ok"
        state = str(status_obj.get("State") or "").lower()
        if state in ("absent", "disabled", "unavailableoffline"):
            return "na"
        health = str(status_obj.get("Health") or "OK").lower()
        if health == "critical":
            return "critical"
        if health == "warning":
            return "warn"
        return "ok"

    def _fetch_sensors(self) -> list[dict[str, Any]]:
        sensors: list[dict[str, Any]] = []
        if not self._chassis_uri:
            return sensors
        idx = 1
        try:
            thermal = self._get(f"{self._chassis_uri}/Thermal")
            for t in thermal.get("Temperatures") or []:
                val = t.get("ReadingCelsius")
                unc = t.get("UpperThresholdNonCritical")
                ucr = t.get("UpperThresholdCritical")
                th = " / ".join(p for p in (f"告警 {unc}" if unc is not None else "", f"严重 {ucr}" if ucr is not None else "") if p) or "-"
                sensors.append({
                    "id": idx,
                    "name": str(t.get("Name") or f"Temp #{idx}"),
                    "category": "Temperature",
                    "category_zh": "温度",
                    "value": float(val) if val is not None else None,
                    "unit": "°C",
                    "display": f"{val:g} °C" if val is not None else "N/A",
                    "thresholds": th,
                    "status": "na" if val is None else self._rf_health_to_status(t.get("Status")),
                })
                idx += 1
            for f in thermal.get("Fans") or []:
                val = f.get("Reading")
                unit = str(f.get("ReadingUnits") or "RPM")
                sensors.append({
                    "id": idx,
                    "name": str(f.get("Name") or f.get("FanName") or f"Fan #{idx}"),
                    "category": "Fan",
                    "category_zh": "风扇",
                    "value": float(val) if val is not None else None,
                    "unit": unit,
                    "display": f"{val:g} {unit}".strip() if val is not None else "N/A",
                    "thresholds": "-",
                    "status": "na" if val is None else self._rf_health_to_status(f.get("Status")),
                })
                idx += 1
        except Exception:
            pass

        try:
            pwr = self._get(f"{self._chassis_uri}/Power")
            for pc in pwr.get("PowerControl") or []:
                watts = pc.get("PowerConsumedWatts")
                if watts is not None:
                    sensors.append({
                        "id": idx,
                        "name": str(pc.get("Name") or "整机实时功耗"),
                        "category": "Power",
                        "category_zh": "功耗",
                        "value": float(watts),
                        "unit": "W",
                        "display": f"{watts:g} W",
                        "thresholds": "-",
                        "status": "ok",
                    })
                    idx += 1
            for v in pwr.get("Voltages") or []:
                val = v.get("ReadingVolts")
                sensors.append({
                    "id": idx,
                    "name": str(v.get("Name") or f"Voltage #{idx}"),
                    "category": "Voltage",
                    "category_zh": "电压",
                    "value": float(val) if val is not None else None,
                    "unit": "V",
                    "display": f"{val:g} V" if val is not None else "N/A",
                    "thresholds": "-",
                    "status": "na" if val is None else self._rf_health_to_status(v.get("Status")),
                })
                idx += 1
        except Exception:
            pass
        return sensors

    def _fetch_sel(self, mgr_data: dict[str, Any]) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        log_col = (mgr_data.get("LogServices") or {}).get("@odata.id")
        if not log_col:
            return entries
        try:
            col = self._get(log_col)
            members = col.get("Members") or []
            target = ""
            for m in members:
                uri = str(m.get("@odata.id") or "")
                if any(k in uri.lower() for k in ("sel", "event", "log1")):
                    target = uri
                    break
            if not target and members:
                target = str(members[0].get("@odata.id") or "")
            if not target:
                return entries
            svc = self._get(target)
            ent_uri = (svc.get("Entries") or {}).get("@odata.id") or f"{target}/Entries"
            ent_col = self._get(ent_uri)
            for idx, m in enumerate(ent_col.get("Members") or [], start=1):
                sev_raw = str(m.get("Severity") or "OK").lower()
                sev = "error" if sev_raw == "critical" else ("warn" if sev_raw == "warning" else "ok")
                entries.append({
                    "id": m.get("Id", idx),
                    "timestamp": str(m.get("Created") or "-")[:19].replace("T", " "),
                    "sensor": str(m.get("SensorType") or m.get("EntryType") or "SEL"),
                    "category": str(m.get("SensorType") or "System"),
                    "direction": sev_raw.upper(),
                    "message": str(m.get("Message") or m.get("Name") or ""),
                    "severity": sev,
                })
        except Exception:
            pass
        entries.reverse()
        return entries[:80]

    def chassis_control(self, action: str) -> str:
        act = (action or "").lower().strip()
        if act not in POWER_ACTIONS:
            raise IpmiError(f"不支持的电源动作: {action}")
        _, rf_type, label = POWER_ACTIONS[act]
        if not self._system_uri:
            raise IpmiError("未发现 Redfish System 资源")
        c = self._ensure_client()
        resp = c.post(f"{self._system_uri}/Actions/ComputerSystem.Reset", json={"ResetType": rf_type})
        if resp.status_code >= 400:
            raise IpmiError(f"Redfish 电源操作失败 (HTTP {resp.status_code}): {resp.text[:160]}")
        return f"已通过 Redfish 发送电源指令：{label}"

    def chassis_identify(self, interval_sec: int = 15, force_on: bool = False) -> str:
        if not self._system_uri:
            raise IpmiError("未发现 Redfish System 资源")
        c = self._ensure_client()
        turn_on = force_on or interval_sec > 0
        payload = {"LocationIndicatorActive": turn_on, "IndicatorLED": "Lit" if turn_on else "Off"}
        resp = c.patch(self._system_uri, json=payload)
        if resp.status_code >= 400:
            raise IpmiError(f"Redfish 定位灯控制失败 (HTTP {resp.status_code})")
        return "已点亮机箱 UID 定位灯" if turn_on else "已关闭机箱 UID 定位灯"

    def set_boot_device(self, device: str, *, persistent: bool = False, efi: bool = False) -> str:
        dev = (device or "none").lower().strip()
        if dev not in BOOT_DEVICES:
            raise IpmiError(f"不支持的引导设备: {device}")
        _, rf_target, label = BOOT_DEVICES[dev]
        if not self._system_uri:
            raise IpmiError("未发现 Redfish System 资源")
        c = self._ensure_client()
        enabled = "Disabled" if dev == "none" else ("Continuous" if persistent else "Once")
        body: dict[str, Any] = {
            "Boot": {
                "BootSourceOverrideTarget": rf_target,
                "BootSourceOverrideEnabled": enabled,
            }
        }
        if efi:
            body["Boot"]["BootSourceOverrideMode"] = "UEFI"
        resp = c.patch(self._system_uri, json=body)
        if resp.status_code >= 400:
            raise IpmiError(f"Redfish 设置引导项失败 (HTTP {resp.status_code})")
        return f"已通过 Redfish 设置引导设备：{label}"

    def clear_sel(self) -> str:
        if not self._manager_uri:
            raise IpmiError("未发现 Redfish Manager 资源")
        mgr = self._get(self._manager_uri)
        log_col = (mgr.get("LogServices") or {}).get("@odata.id")
        target = self._first_member(log_col) if log_col else ""
        if not target:
            raise IpmiError("未找到可清空的 Redfish 日志服务")
        c = self._ensure_client()
        resp = c.post(f"{target}/Actions/LogService.ClearLog", json={})
        if resp.status_code >= 400:
            raise IpmiError(f"Redfish 清空日志失败 (HTTP {resp.status_code})")
        return "已通过 Redfish 清空系统事件日志"

    def close(self) -> None:
        c = self._client
        self._client = None
        self._root_info = {}
        if c is not None:
            try:
                c.close()
            except Exception:
                pass


# ── 托管多标签 IPMI / BMC 会话（统一封装 IPMI 2.0 + Redfish + SOL 串口终端） ──


class IpmiBmcSession:
    """软件内标签页托管的 IPMI / Redfish BMC 会话（纯数据与协议层，不持有任何 Flet 控件引用）。"""

    def __init__(self, host_item: dict[str, Any], *, session_id: Optional[str] = None) -> None:
        self.session_id = session_id or f"ipmi-{uuid.uuid4().hex[:8]}"
        self.host_item = dict(host_item)
        self._opts = dict(host_item.get("ipmi_options") or {})

        self._lock = threading.RLock()
        self._ui_listener: Optional[Callable[[], None]] = None
        self._ipmi_client: Optional[Ipmi2RmcpClient] = None
        self._redfish_client: Optional[RedfishBmcClient] = None

        self.active_transport: str = ""  # "ipmi2" | "redfish"
        self.status_text: str = "正在连接 BMC..."
        self.last_error: str = ""
        self.last_refreshed_at: str = ""
        self.loading: bool = False
        self.snapshot: dict[str, Any] = {}

        # SOL 交互式串口终端缓冲与线程
        self.sol_screen = Vt100ScreenBuffer(cols=110, rows=26, max_scrollback=500)
        self.sol_active: bool = False
        self.sol_status_text: str = "SOL 未启动"
        self._sol_stop = threading.Event()
        self._sol_thread: Optional[threading.Thread] = None
        self._last_ui_notify: float = 0.0
        self._closed = False

        AppLifecycleRegistry.register(f"ipmi_tab:{self.session_id}", self.close)

    @property
    def is_running(self) -> bool:
        if self._closed:
            return False
        if self.active_transport == "ipmi2" and self._ipmi_client is not None:
            return self._ipmi_client.connected
        if self.active_transport == "redfish" and self._redfish_client is not None:
            return self._redfish_client.connected
        return False

    def set_ui_listener(self, cb: Optional[Callable[[], None]]) -> None:
        with self._lock:
            self._ui_listener = cb

    def _notify_ui(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_ui_notify) < 0.025:
            return
        self._last_ui_notify = now
        cb = self._ui_listener
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def connect_and_refresh(self) -> dict[str, Any]:
        """建立 BMC 连接（按 transport 偏好自动选择 IPMI 2.0 或 Redfish）并拉取全量状态快照。"""
        with self._lock:
            if self._closed:
                return {}
            self.loading = True
            self.last_error = ""
            self.status_text = "正在连接 BMC..."
        self._notify_ui(force=True)

        host = str(self.host_item.get("host") or "").strip()
        port = int(self.host_item.get("port") or 623)
        user = str(self.host_item.get("username") or "").strip()
        pwd = str(self.host_item.get("password") or "")
        transport = str(self._opts.get("transport") or "auto").lower().strip()
        suite = str(self._opts.get("cipher_suite") or "auto").strip()
        priv = str(self._opts.get("privilege") or "admin").strip()
        rf_port = int(self._opts.get("redfish_port") or 443)
        verify_tls = bool(self._opts.get("verify_tls", False))

        errors: list[str] = []

        if transport in ("auto", "ipmi2"):
            client = Ipmi2RmcpClient(
                host,
                port,
                user,
                pwd,
                privilege=priv,
                cipher_suite=suite,
                timeout=3.5,
            )
            try:
                client.connect()
                with self._lock:
                    if self._ipmi_client is not None:
                        self._ipmi_client.close()
                    self._ipmi_client = client
                    self.active_transport = "ipmi2"
                    self.status_text = f"已连接 · IPMI 2.0 ({client.suite_label})"
                return self.refresh_all()
            except Exception as exc:
                client.close()
                errors.append(f"IPMI 2.0: {exc}")

        if transport in ("auto", "redfish"):
            rf = RedfishBmcClient(host, rf_port, user, pwd, verify_tls=verify_tls, timeout=6.0)
            try:
                rf.connect()
                with self._lock:
                    if self._redfish_client is not None:
                        self._redfish_client.close()
                    self._redfish_client = rf
                    self.active_transport = "redfish"
                    self.status_text = "已连接 · Redfish HTTPS"
                return self.refresh_all()
            except Exception as exc:
                rf.close()
                errors.append(f"Redfish: {exc}")

        err_msg = "；".join(errors) or "BMC 连接失败"
        with self._lock:
            self.loading = False
            self.last_error = err_msg
            self.status_text = "连接失败"
        self._notify_ui(force=True)
        raise IpmiError(err_msg)

    def refresh_all(self) -> dict[str, Any]:
        with self._lock:
            if not self.is_running:
                raise IpmiError("BMC 会话尚未连接")
            self.loading = True
        self._notify_ui(force=True)

        try:
            if self.active_transport == "ipmi2" and self._ipmi_client is not None:
                c = self._ipmi_client
                device = {}
                try:
                    device = c.get_device_id()
                except Exception:
                    pass
                chassis = {}
                try:
                    chassis = c.get_chassis_status()
                except Exception:
                    pass
                boot = c.get_boot_options()
                fru = c.get_fru_info()
                lan = c.get_lan_info()
                sensors = c.get_sensors()
                sel = c.get_sel_entries()
                snap = {
                    "transport": "ipmi2",
                    "suite": c.suite_label,
                    "device": device,
                    "chassis": chassis,
                    "boot": boot,
                    "fru": fru,
                    "lan": lan,
                    "sensors": sensors,
                    "sel": sel,
                }
            elif self.active_transport == "redfish" and self._redfish_client is not None:
                snap = self._redfish_client.fetch_snapshot()
                snap["transport"] = "redfish"
            else:
                raise IpmiError("未初始化有效 BMC 传输引擎")

            with self._lock:
                self.snapshot = snap
                self.last_error = ""
                self.last_refreshed_at = time.strftime("%H:%M:%S")
                self.loading = False
            self._notify_ui(force=True)
            return snap
        except Exception as exc:
            with self._lock:
                self.loading = False
                self.last_error = str(exc)
            self._notify_ui(force=True)
            raise

    def power_action(self, action: str) -> str:
        if self.active_transport == "ipmi2" and self._ipmi_client is not None:
            msg = self._ipmi_client.chassis_control(action)
        elif self.active_transport == "redfish" and self._redfish_client is not None:
            msg = self._redfish_client.chassis_control(action)
        else:
            raise IpmiError("请先连接 BMC")
        try:
            self.refresh_all()
        except Exception:
            pass
        return msg

    def set_identify_led(self, interval_sec: int = 15, force_on: bool = False) -> str:
        if self.active_transport == "ipmi2" and self._ipmi_client is not None:
            msg = self._ipmi_client.chassis_identify(interval_sec=interval_sec, force_on=force_on)
        elif self.active_transport == "redfish" and self._redfish_client is not None:
            msg = self._redfish_client.chassis_identify(interval_sec=interval_sec, force_on=force_on)
        else:
            raise IpmiError("请先连接 BMC")
        try:
            self.refresh_all()
        except Exception:
            pass
        return msg

    def set_boot_device(self, device: str, *, persistent: bool = False, efi: bool = False) -> str:
        if self.active_transport == "ipmi2" and self._ipmi_client is not None:
            msg = self._ipmi_client.set_boot_device(device, persistent=persistent, efi=efi)
        elif self.active_transport == "redfish" and self._redfish_client is not None:
            msg = self._redfish_client.set_boot_device(device, persistent=persistent, efi=efi)
        else:
            raise IpmiError("请先连接 BMC")
        try:
            self.refresh_all()
        except Exception:
            pass
        return msg

    def clear_sel(self) -> str:
        if self.active_transport == "ipmi2" and self._ipmi_client is not None:
            msg = self._ipmi_client.clear_sel()
        elif self.active_transport == "redfish" and self._redfish_client is not None:
            msg = self._redfish_client.clear_sel()
        else:
            raise IpmiError("请先连接 BMC")
        try:
            self.refresh_all()
        except Exception:
            pass
        return msg

    # ── SOL 交互串口终端控制 ──

    def start_sol(self) -> None:
        if self.active_transport != "ipmi2" or self._ipmi_client is None or not self._ipmi_client.connected:
            raise IpmiError("SOL 串口终端仅支持 IPMI 2.0 (RMCP+ UDP 623) 连接模式")
        with self._lock:
            if self.sol_active:
                return
            self._ipmi_client.activate_sol()
            self.sol_active = True
            self.sol_status_text = "SOL 串口已连接"
            self._sol_stop.clear()
            self.sol_screen.feed_text(
                f"\r\n[IPMI SOL 已激活: {self.host_item.get('host')}:{self.host_item.get('port', 623)}]\r\n"
                "提示：按 Enter 唤醒串口提示符，支持 Ctrl+C / Tab / 方向键 / BIOS 功能键。\r\n"
            )
            self._sol_thread = threading.Thread(target=self._sol_loop, daemon=True, name=f"ipmi-sol-{self.session_id}")
            self._sol_thread.start()
        self._notify_ui(force=True)

    def stop_sol(self) -> None:
        with self._lock:
            self._sol_stop.set()
            was = self.sol_active
            self.sol_active = False
            self.sol_status_text = "SOL 已断开"
            if was and self._ipmi_client is not None:
                self._ipmi_client.deactivate_sol()
        self._notify_ui(force=True)

    def send_sol(self, data: bytes, *, send_break: bool = False) -> None:
        if not self.sol_active or self._ipmi_client is None:
            return
        try:
            self._ipmi_client.send_sol_data(data, send_break=send_break)
        except Exception as exc:
            self.sol_screen.feed_text(f"\r\n[SOL 发送异常] {exc}\r\n")
            self._notify_ui(force=True)

    def _sol_loop(self) -> None:
        last_ka = time.monotonic()
        while not self._sol_stop.is_set() and not self._closed:
            client = self._ipmi_client
            if client is None or not client.connected or not self.sol_active:
                break
            chunk = client.poll_sol_data(timeout=0.04)
            if chunk:
                self.sol_screen.feed_bytes(chunk)
                self._notify_ui(force=False)
            now = time.monotonic()
            if now - last_ka >= 20.0:
                last_ka = now
                try:
                    client.ipmi_cmd(NETFN_APP, 0x01)
                except Exception:
                    pass
        with self._lock:
            if self.sol_active:
                self.sol_active = False
                self.sol_status_text = "SOL 已断开"
        self._notify_ui(force=True)

    def close(self) -> None:
        AppLifecycleRegistry.unregister(f"ipmi_tab:{self.session_id}")
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._sol_stop.set()
            self.sol_active = False
            self._ui_listener = None
            ipmi_c = self._ipmi_client
            rf_c = self._redfish_client
            self._ipmi_client = None
            self._redfish_client = None
        if ipmi_c is not None:
            try:
                ipmi_c.close()
            except Exception:
                pass
        if rf_c is not None:
            try:
                rf_c.close()
            except Exception:
                pass
