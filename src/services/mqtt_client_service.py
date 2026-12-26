# -*- coding: utf-8 -*-
"""零新增依赖 MQTT 3.1.1 协议客户端服务（纯 Python asyncio + ssl + struct 实现，支持加密连接保管箱）。"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import os
import ssl
import struct
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from services.config_service import ConfigService


_CONNACK_ERRORS = {
    0: "连接成功",
    1: "协议版本不支持 (Refused: unacceptable protocol version)",
    2: "Client ID 被拒绝 (Refused: identifier rejected)",
    3: "Broker 服务不可用 (Refused: server unavailable)",
    4: "用户名或密码错误 (Refused: bad user name or password)",
    5: "未授权访问 (Refused: not authorized)",
}


def encode_mqtt_varint(length: int) -> bytes:
    """编码 MQTT 3.1.1 可变长度 Remaining Length（1~4 字节）。"""
    if length < 0 or length > 268_435_455:
        raise ValueError(f"MQTT Remaining Length 超出范围: {length}")
    out = bytearray()
    x = length
    while True:
        encoded = x % 128
        x //= 128
        if x > 0:
            encoded |= 0x80
        out.append(encoded)
        if x == 0:
            break
    return bytes(out)


async def read_mqtt_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    """从字节流完整读取一个 MQTT 3.1.1 控制报文，返回 (first_header_byte, body_bytes)。"""
    first = await reader.readexactly(1)
    header_byte = first[0]
    multiplier = 1
    rem_len = 0
    for _ in range(4):
        b = (await reader.readexactly(1))[0]
        rem_len += (b & 0x7F) * multiplier
        if (b & 0x80) == 0:
            break
        multiplier *= 128
    else:
        raise ValueError("MQTT Remaining Length 格式损坏")
    if rem_len > 16 * 1024 * 1024:
        raise ValueError("MQTT 报文长度超过 16MB 上限")
    body = await reader.readexactly(rem_len) if rem_len > 0 else b""
    return header_byte, body


def encode_mqtt_utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    if len(raw) > 65535:
        raise ValueError("MQTT UTF-8 字段超过 65535 字节限制")
    return struct.pack(">H", len(raw)) + raw


def decode_mqtt_utf8(buf: bytes, offset: int = 0) -> tuple[str, int]:
    if offset + 2 > len(buf):
        raise ValueError("MQTT UTF-8 字段长度不足")
    slen = struct.unpack(">H", buf[offset : offset + 2])[0]
    end = offset + 2 + slen
    if end > len(buf):
        raise ValueError("MQTT UTF-8 字符串内容截断")
    return buf[offset + 2 : end].decode("utf-8", errors="replace"), end


def mqtt_topic_matches(sub_filter: str, topic: str) -> bool:
    """判断 MQTT 主题过滤器（含 + 与 # 通配符）是否匹配指定主题。"""
    if sub_filter == "#":
        return True
    f_parts = sub_filter.split("/")
    t_parts = topic.split("/")
    for idx, fp in enumerate(f_parts):
        if fp == "#":
            return True
        if idx >= len(t_parts):
            return False
        if fp != "+" and fp != t_parts[idx]:
            return False
    return len(f_parts) == len(t_parts)


class MqttLiveSession:
    """后台独立事件循环线程驱动的 MQTT 3.1.1 长连接会话。"""

    def __init__(self, on_event: Optional[Callable[[dict[str, Any]], None]] = None) -> None:
        self.on_event = on_event
        self._lock = threading.RLock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._connected = False
        self._closing = False
        self._packet_id = 0
        self._pending_acks: dict[int, asyncio.Future[Any]] = {}
        self._subscriptions: dict[str, dict[str, Any]] = {}
        self._messages: list[dict[str, Any]] = []
        self._next_msg_id = 1
        self._endpoint = ""

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def endpoint(self) -> str:
        return self._endpoint

    def get_subscriptions(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._subscriptions.values()]

    def get_messages(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._messages)

    def clear_messages(self) -> None:
        with self._lock:
            self._messages.clear()

    def _emit(self, payload: dict[str, Any]) -> None:
        cb = self.on_event
        if callable(cb):
            try:
                cb(payload)
            except Exception:
                pass

    def _alloc_packet_id(self) -> int:
        with self._lock:
            self._packet_id = (self._packet_id % 65535) + 1
            return self._packet_id

    def _record_message(
        self,
        *,
        direction: str,
        topic: str,
        payload_bytes: bytes,
        qos: int = 0,
        retain: bool = False,
    ) -> dict[str, Any]:
        try:
            text = payload_bytes.decode("utf-8")
            is_binary = False
        except UnicodeDecodeError:
            text = f"<HEX {len(payload_bytes)}B> {payload_bytes.hex()}"
            is_binary = True

        with self._lock:
            mid = self._next_msg_id
            self._next_msg_id += 1
            if direction == "in":
                for sub_key, meta in self._subscriptions.items():
                    if mqtt_topic_matches(sub_key, topic):
                        meta["count"] = int(meta.get("count", 0)) + 1
            entry = {
                "id": mid,
                "time": dt.datetime.now().strftime("%H:%M:%S.%f")[:-3],
                "direction": direction,  # "in" | "out"
                "topic": topic,
                "payload": text,
                "size_bytes": len(payload_bytes),
                "qos": int(qos),
                "retain": bool(retain),
                "is_binary": is_binary,
            }
            self._messages.append(entry)
            if len(self._messages) > 500:
                self._messages = self._messages[-500:]
        self._emit({"type": "message", "entry": entry})
        return entry

    def connect(
        self,
        *,
        host: str,
        port: int = 1883,
        use_tls: bool = False,
        client_id: str = "",
        username: str = "",
        password: str = "",
        keepalive: int = 30,
        clean_session: bool = True,
        timeout: float = 8.0,
    ) -> dict[str, Any]:
        self.disconnect()
        host_clean = host.strip()
        if not host_clean:
            raise ValueError("请输入 MQTT Broker 主机地址")
        cid = client_id.strip() or f"mtools-{uuid.uuid4().hex[:8]}"
        ready_evt = threading.Event()
        result_box: dict[str, Any] = {}

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            try:
                loop.run_until_complete(
                    self._session_main(
                        host=host_clean,
                        port=int(port),
                        use_tls=use_tls,
                        client_id=cid,
                        username=username,
                        password=password,
                        keepalive=max(5, int(keepalive)),
                        clean_session=clean_session,
                        timeout=timeout,
                        ready_evt=ready_evt,
                        result_box=result_box,
                    )
                )
            except Exception as exc:
                if not ready_evt.is_set():
                    result_box["error"] = str(exc)
                    ready_evt.set()
            finally:
                self._connected = False
                try:
                    loop.close()
                except Exception:
                    pass
                self._loop = None
                self._emit({"type": "disconnected"})

        self._closing = False
        self._thread = threading.Thread(target=_runner, name="mtools-mqtt-session", daemon=True)
        self._thread.start()
        if not ready_evt.wait(timeout=timeout + 2.0):
            self.disconnect()
            raise TimeoutError("连接 MQTT Broker 超时")
        if "error" in result_box:
            self.disconnect()
            raise RuntimeError(result_box["error"])
        return result_box

    async def _session_main(
        self,
        *,
        host: str,
        port: int,
        use_tls: bool,
        client_id: str,
        username: str,
        password: str,
        keepalive: int,
        clean_session: bool,
        timeout: float,
        ready_evt: threading.Event,
        result_box: dict[str, Any],
    ) -> None:
        ssl_ctx: Optional[ssl.SSLContext] = None
        if use_tls:
            ssl_ctx = ssl.create_default_context()

        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ssl_ctx),
            timeout=timeout,
        )
        self._reader = reader
        self._writer = writer

        # 构造 CONNECT 报文 (0x10)
        flags = 0x02 if clean_session else 0x00
        payload_parts = [encode_mqtt_utf8(client_id)]
        if username:
            flags |= 0x80
            payload_parts.append(encode_mqtt_utf8(username))
            if password:
                flags |= 0x40
                payload_parts.append(encode_mqtt_utf8(password))
        var_header = encode_mqtt_utf8("MQTT") + struct.pack(">BBH", 4, flags, keepalive)
        body = var_header + b"".join(payload_parts)
        writer.write(b"\x10" + encode_mqtt_varint(len(body)) + body)
        await writer.drain()

        hdr, connack_body = await asyncio.wait_for(read_mqtt_packet(reader), timeout=timeout)
        if (hdr >> 4) != 2 or len(connack_body) < 2:
            raise RuntimeError("未收到合法的 MQTT CONNACK 响应")
        rc = connack_body[1]
        if rc != 0:
            raise RuntimeError(_CONNACK_ERRORS.get(rc, f"Broker 拒绝连接 (code={rc})"))

        scheme = "mqtts" if use_tls else "mqtt"
        self._endpoint = f"{scheme}://{host}:{port}"
        self._connected = True
        result_box.update(
            {
                "ok": True,
                "endpoint": self._endpoint,
                "client_id": client_id,
                "session_present": bool(connack_body[0] & 0x01),
            }
        )
        ready_evt.set()
        self._emit({"type": "connected", "endpoint": self._endpoint, "client_id": client_id})

        ping_task = asyncio.create_task(self._keepalive_loop(keepalive))
        try:
            await self._read_loop(reader, writer)
        finally:
            ping_task.cancel()
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _keepalive_loop(self, keepalive: int) -> None:
        interval = max(4.0, keepalive * 0.75)
        while self._connected and not self._closing:
            await asyncio.sleep(interval)
            if not self._connected or self._closing or not self._writer:
                break
            try:
                self._writer.write(b"\xc0\x00")
                await self._writer.drain()
            except Exception:
                break

    async def _read_loop(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while not self._closing:
            try:
                hdr, body = await read_mqtt_packet(reader)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                break
            ptype = hdr >> 4
            flags = hdr & 0x0F

            if ptype == 3:  # PUBLISH
                qos = (flags >> 1) & 0x03
                retain = bool(flags & 0x01)
                topic, pos = decode_mqtt_utf8(body, 0)
                pkt_id: Optional[int] = None
                if qos >= 1:
                    pkt_id = struct.unpack(">H", body[pos : pos + 2])[0]
                    pos += 2
                payload = body[pos:]
                if qos == 1 and pkt_id is not None:
                    writer.write(b"\x40\x02" + struct.pack(">H", pkt_id))
                    await writer.drain()
                self._record_message(direction="in", topic=topic, payload_bytes=payload, qos=qos, retain=retain)
            elif ptype in (4, 9, 11):  # PUBACK(4), SUBACK(9), UNSUBACK(11)
                if len(body) >= 2:
                    pid = struct.unpack(">H", body[:2])[0]
                    fut = self._pending_acks.pop(pid, None)
                    if fut and not fut.done():
                        fut.set_result(body[2:])
            elif ptype == 13:  # PINGRESP
                continue

    def subscribe(self, topic_filter: str, qos: int = 0, timeout: float = 5.0) -> dict[str, Any]:
        tf = topic_filter.strip()
        if not tf:
            raise ValueError("订阅 Topic 不能为空")
        if not self._connected or not self._loop:
            raise RuntimeError("尚未连接 MQTT Broker")
        qos_val = 1 if int(qos) >= 1 else 0
        fut = asyncio.run_coroutine_threadsafe(self._subscribe_coro(tf, qos_val), self._loop)
        granted = fut.result(timeout=timeout)
        with self._lock:
            existing = self._subscriptions.get(tf)
            self._subscriptions[tf] = {
                "topic": tf,
                "qos": qos_val,
                "granted_qos": granted,
                "count": int(existing["count"]) if existing else 0,
            }
        self._emit({"type": "subscribed", "topic": tf, "qos": qos_val})
        return {"ok": True, "topic": tf, "qos": qos_val, "granted_qos": granted}

    async def _subscribe_coro(self, topic_filter: str, qos: int) -> int:
        if not self._writer:
            raise RuntimeError("连接已关闭")
        pid = self._alloc_packet_id()
        ack_fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._pending_acks[pid] = ack_fut
        body = struct.pack(">H", pid) + encode_mqtt_utf8(topic_filter) + struct.pack(">B", qos)
        self._writer.write(b"\x82" + encode_mqtt_varint(len(body)) + body)
        await self._writer.drain()
        ack_payload = await asyncio.wait_for(ack_fut, timeout=5.0)
        rc = ack_payload[0] if ack_payload else qos
        if rc == 0x80:
            raise RuntimeError(f"Broker 拒绝订阅主题: {topic_filter}")
        return int(rc)

    def unsubscribe(self, topic_filter: str, timeout: float = 5.0) -> dict[str, Any]:
        tf = topic_filter.strip()
        if not self._connected or not self._loop:
            raise RuntimeError("尚未连接 MQTT Broker")
        fut = asyncio.run_coroutine_threadsafe(self._unsubscribe_coro(tf), self._loop)
        fut.result(timeout=timeout)
        with self._lock:
            self._subscriptions.pop(tf, None)
        self._emit({"type": "unsubscribed", "topic": tf})
        return {"ok": True, "topic": tf}

    async def _unsubscribe_coro(self, topic_filter: str) -> None:
        if not self._writer:
            return
        pid = self._alloc_packet_id()
        ack_fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._pending_acks[pid] = ack_fut
        body = struct.pack(">H", pid) + encode_mqtt_utf8(topic_filter)
        self._writer.write(b"\xa2" + encode_mqtt_varint(len(body)) + body)
        await self._writer.drain()
        await asyncio.wait_for(ack_fut, timeout=5.0)

    def publish(
        self,
        topic: str,
        payload: str | bytes,
        *,
        qos: int = 0,
        retain: bool = False,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        tp = topic.strip()
        if not tp:
            raise ValueError("发布 Topic 不能为空")
        if "+" in tp or "#" in tp:
            raise ValueError("发布 Topic 不能包含通配符 + 或 #")
        if not self._connected or not self._loop:
            raise RuntimeError("尚未连接 MQTT Broker")
        raw_bytes = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        qos_val = 1 if int(qos) >= 1 else 0
        fut = asyncio.run_coroutine_threadsafe(
            self._publish_coro(tp, raw_bytes, qos=qos_val, retain=retain),
            self._loop,
        )
        fut.result(timeout=timeout)
        entry = self._record_message(direction="out", topic=tp, payload_bytes=raw_bytes, qos=qos_val, retain=retain)
        return {"ok": True, "entry": entry}

    async def _publish_coro(self, topic: str, raw_bytes: bytes, *, qos: int, retain: bool) -> None:
        if not self._writer:
            raise RuntimeError("连接已关闭")
        first_byte = 0x30 | ((qos & 0x03) << 1) | (0x01 if retain else 0x00)
        var_hdr = encode_mqtt_utf8(topic)
        ack_fut: Optional[asyncio.Future[bytes]] = None
        if qos == 1:
            pid = self._alloc_packet_id()
            var_hdr += struct.pack(">H", pid)
            ack_fut = asyncio.get_running_loop().create_future()
            self._pending_acks[pid] = ack_fut
        body = var_hdr + raw_bytes
        self._writer.write(bytes([first_byte]) + encode_mqtt_varint(len(body)) + body)
        await self._writer.drain()
        if ack_fut is not None:
            await asyncio.wait_for(ack_fut, timeout=5.0)

    def disconnect(self) -> None:
        self._closing = True
        loop = self._loop
        if loop and self._connected:
            async def _send_disc() -> None:
                if self._writer:
                    try:
                        self._writer.write(b"\xe0\x00")
                        await self._writer.drain()
                        self._writer.close()
                    except Exception:
                        pass

            try:
                asyncio.run_coroutine_threadsafe(_send_disc(), loop).result(timeout=1.5)
            except Exception:
                pass
        self._connected = False
        with self._lock:
            self._subscriptions.clear()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self._thread = None


class MqttClientService:
    """MQTT 连接档案加密存储与一次性/长连接调用服务。"""

    def __init__(self, config_service: Optional[ConfigService] = None, store_path: Optional[Path] = None) -> None:
        self.config_service = config_service
        base = config_service.get_data_dir() if config_service else Path.cwd()
        self.store_path = Path(store_path) if store_path else (Path(base) / "mqtt_connections.dat")
        self._lock = threading.RLock()
        self._profiles: list[dict[str, Any]] = self._load_profiles()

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

    def _load_profiles(self) -> list[dict[str, Any]]:
        if not self.store_path.is_file():
            return []
        try:
            text = self.store_path.read_text(encoding="utf-8").strip()
            if not text:
                return []
            raw = base64.urlsafe_b64decode(text)
            secret, _ = self._get_crypto()
            salt, token = raw[:16], raw[16:]
            fernet = ConfigService._get_fernet(secret, salt)
            parsed = json.loads(fernet.decrypt(token).decode("utf-8"))
            if isinstance(parsed, dict) and isinstance(parsed.get("profiles"), list):
                return parsed["profiles"]
        except Exception:
            pass
        return []

    def _save_profiles(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"profiles": self._profiles}, ensure_ascii=False).encode("utf-8")
        secret, salt = self._get_crypto()
        fernet = ConfigService._get_fernet(secret, salt)
        encrypted = base64.urlsafe_b64encode(salt + fernet.encrypt(payload)).decode("ascii")
        tmp = self.store_path.with_name(f"{self.store_path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        tmp.write_text(encrypted, encoding="utf-8")
        os.replace(tmp, self.store_path)

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(p) for p in self._profiles]

    def save_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            pid = str(profile.get("id") or uuid.uuid4().hex[:10])
            entry = {
                "id": pid,
                "name": str(profile.get("name") or profile.get("host") or "MQTT Broker").strip(),
                "scheme": str(profile.get("scheme") or "mqtt"),
                "host": str(profile.get("host") or "").strip(),
                "port": int(profile.get("port") or (8883 if profile.get("scheme") == "mqtts" else 1883)),
                "client_id": str(profile.get("client_id") or "").strip(),
                "username": str(profile.get("username") or "").strip(),
                "password": str(profile.get("password") or ""),
            }
            for idx, cur in enumerate(self._profiles):
                if cur.get("id") == pid:
                    self._profiles[idx] = entry
                    self._save_profiles()
                    return dict(entry)
            self._profiles.append(entry)
            self._save_profiles()
            return dict(entry)

    def delete_profile(self, profile_id: str) -> bool:
        with self._lock:
            before = len(self._profiles)
            self._profiles = [p for p in self._profiles if p.get("id") != profile_id]
            if len(self._profiles) != before:
                self._save_profiles()
                return True
            return False

    @staticmethod
    def publish_once(
        *,
        host: str,
        port: int = 1883,
        use_tls: bool = False,
        topic: str,
        payload: str,
        qos: int = 0,
        retain: bool = False,
        username: str = "",
        password: str = "",
        timeout: float = 6.0,
    ) -> dict[str, Any]:
        """无状态单次连接并发布一条 MQTT 消息（供 MCP Server 调用）。"""
        sess = MqttLiveSession()
        try:
            sess.connect(
                host=host,
                port=port,
                use_tls=use_tls,
                username=username,
                password=password,
                timeout=timeout,
            )
            res = sess.publish(topic, payload, qos=qos, retain=retain, timeout=timeout)
            return {"ok": True, "endpoint": sess.endpoint, "topic": topic, "size_bytes": res["entry"]["size_bytes"]}
        finally:
            sess.disconnect()
