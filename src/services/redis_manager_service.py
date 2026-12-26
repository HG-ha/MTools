# -*- coding: utf-8 -*-
"""Redis 可视化管理服务（SCAN 前缀树、五大数据结构读写、安全命令终端与监控）。"""

from __future__ import annotations

import base64
import json
import os
import shlex
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import redis

from services.config_service import ConfigService


_READONLY_REDIS_CMDS = {
    "PING", "ECHO", "INFO", "DBSIZE", "TIME", "SCAN", "TYPE", "TTL", "PTTL", "EXISTS",
    "SELECT", "KEYS",
    "GET", "MGET", "STRLEN", "GETRANGE",
    "HGET", "HMGET", "HGETALL", "HKEYS", "HVALS", "HLEN", "HEXISTS", "HSCAN",
    "LLEN", "LRANGE", "LINDEX",
    "SCARD", "SMEMBERS", "SISMEMBER", "SRANDMEMBER", "SSCAN",
    "ZCARD", "ZRANGE", "ZREVRANGE", "ZSCORE", "ZRANK", "ZCOUNT", "ZSCAN",
    "XLEN", "XRANGE", "XREVRANGE", "XINFO",
}
_READONLY_REDIS_SUBCMDS = {
    "CLIENT": {"LIST", "INFO", "ID", "GETNAME"},
    "MEMORY": {"USAGE", "STATS"},
    "SLOWLOG": {"GET", "LEN"},
}


def _decode_val(v: Any) -> Any:
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return f"<HEX:{v.hex()}>"
    if isinstance(v, list):
        return [_decode_val(x) for x in v]
    if isinstance(v, tuple):
        return [_decode_val(x) for x in v]
    if isinstance(v, set):
        return sorted(_decode_val(x) for x in v)
    if isinstance(v, dict):
        return {str(_decode_val(k)): _decode_val(val) for k, val in v.items()}
    return v


class RedisManagerService:
    """统一 Redis 连接管理、非阻塞 SCAN 浏览、多数据结构读写与实例监控服务。"""

    def __init__(self, config_service: Optional[ConfigService] = None, store_path: Optional[Path] = None) -> None:
        self.config_service = config_service
        base = config_service.get_data_dir() if config_service else Path.cwd()
        self.store_path = Path(store_path) if store_path else (Path(base) / "redis_connections.dat")
        self._lock = threading.RLock()
        self._connections: list[dict[str, Any]] = self._load_connections()

    # ── 本地加密连接保管箱 ──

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

    def _load_connections(self) -> list[dict[str, Any]]:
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
            if isinstance(parsed, dict) and isinstance(parsed.get("connections"), list):
                return parsed["connections"]
        except Exception:
            pass
        return []

    def _save_connections(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"connections": self._connections}, ensure_ascii=False).encode("utf-8")
        secret, salt = self._get_crypto()
        fernet = ConfigService._get_fernet(secret, salt)
        encrypted = base64.urlsafe_b64encode(salt + fernet.encrypt(payload)).decode("ascii")
        tmp = self.store_path.with_name(f"{self.store_path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        tmp.write_text(encrypted, encoding="utf-8")
        os.replace(tmp, self.store_path)

    def list_connections(self, *, mask_secrets: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for item in self._connections:
                c = dict(item)
                if mask_secrets and c.get("password"):
                    c["password"] = "******"
                out.append(c)
            return out

    def get_connection(self, conn_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            for item in self._connections:
                if item.get("id") == conn_id:
                    return dict(item)
        return None

    def upsert_connection(self, data: dict[str, Any]) -> dict[str, Any]:
        host = str(data.get("host") or "").strip()
        if not host:
            raise ValueError("请输入 Redis 主机地址")
        port = int(data.get("port") or 6379)
        db = max(0, min(15, int(data.get("db") or 0)))
        name = str(data.get("name") or "").strip() or f"Redis · {host}:{port}/db{db}"

        with self._lock:
            cid = str(data.get("id") or "").strip() or uuid.uuid4().hex[:12]
            existing = next((x for x in self._connections if x.get("id") == cid), None)
            pwd = data.get("password")
            if pwd is None and existing:
                pwd = existing.get("password", "")
            rec = {
                "id": cid,
                "name": name,
                "host": host,
                "port": port,
                "username": str(data.get("username") or "").strip(),
                "password": str(pwd or ""),
                "db": db,
                "ssl": bool(data.get("ssl", False)),
            }
            if existing is not None:
                self._connections[self._connections.index(existing)] = rec
            else:
                self._connections.append(rec)
            self._save_connections()
            return dict(rec)

    def delete_connection(self, conn_id: str) -> bool:
        with self._lock:
            before = len(self._connections)
            self._connections = [x for x in self._connections if x.get("id") != conn_id]
            if len(self._connections) != before:
                self._save_connections()
                return True
        return False

    # ── 客户端连接与操作 ──

    @staticmethod
    def _client(conn_cfg: dict[str, Any], db_override: Optional[int] = None) -> redis.Redis:
        db_idx = int(db_override if db_override is not None else conn_cfg.get("db", 0))
        return redis.Redis(
            host=str(conn_cfg.get("host") or "127.0.0.1"),
            port=int(conn_cfg.get("port") or 6379),
            username=(str(conn_cfg.get("username") or "").strip() or None),
            password=(str(conn_cfg.get("password") or "") or None),
            db=db_idx,
            ssl=bool(conn_cfg.get("ssl", False)),
            socket_connect_timeout=5,
            socket_timeout=8,
            decode_responses=False,
        )

    @classmethod
    def get_server_info(cls, conn_cfg: dict[str, Any], db_override: Optional[int] = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        r = cls._client(conn_cfg, db_override)
        try:
            r.ping()
            ms = round((time.perf_counter() - t0) * 1000, 1)
            info = r.info()
            db_idx = int(db_override if db_override is not None else conn_cfg.get("db", 0))
            db_stat = info.get(f"db{db_idx}") or {}
            hits = int(info.get("keyspace_hits", 0) or 0)
            misses = int(info.get("keyspace_misses", 0) or 0)
            hit_rate = f"{(hits / (hits + misses) * 100):.1f}%" if (hits + misses) > 0 else "-"
            db_key_counts: dict[int, int] = {}
            for k, v in info.items():
                if isinstance(k, str) and k.startswith("db") and k[2:].isdigit():
                    idx = int(k[2:])
                    if isinstance(v, dict) and "keys" in v:
                        db_key_counts[idx] = int(v["keys"] or 0)
            db_count = 16
            try:
                cfg_db = r.config_get("databases")
                if isinstance(cfg_db, dict) and cfg_db.get("databases"):
                    db_count = max(16, min(64, int(cfg_db["databases"])))
            except Exception:
                pass
            if db_key_counts:
                db_count = max(db_count, max(db_key_counts) + 1)
            return {
                "ok": True,
                "latency_ms": ms,
                "redis_version": str(info.get("redis_version", "-")),
                "mode": str(info.get("redis_mode", "standalone")),
                "os": str(info.get("os", "-")),
                "uptime_days": int(info.get("uptime_in_days", 0) or 0),
                "connected_clients": int(info.get("connected_clients", 0) or 0),
                "used_memory_human": str(info.get("used_memory_human", "0B")),
                "used_memory_peak_human": str(info.get("used_memory_peak_human", "0B")),
                "total_keys_in_db": int(db_stat.get("keys", r.dbsize()) if isinstance(db_stat, dict) else r.dbsize()),
                "hit_rate": hit_rate,
                "instantaneous_ops_per_sec": int(info.get("instantaneous_ops_per_sec", 0) or 0),
                "db_count": db_count,
                "db_key_counts": db_key_counts,
            }
        finally:
            r.close()

    @classmethod
    def scan_keys(
        cls,
        conn_cfg: dict[str, Any],
        *,
        db_override: Optional[int] = None,
        pattern: str = "*",
        limit: int = 200,
    ) -> dict[str, Any]:
        pat = (pattern or "*").strip() or "*"
        max_k = max(1, min(int(limit), 1000))
        r = cls._client(conn_cfg, db_override)
        try:
            found_bytes: list[bytes] = []
            cursor = 0
            while len(found_bytes) < max_k:
                cursor, batch = r.scan(cursor=cursor, match=pat, count=min(200, max_k))
                found_bytes.extend(batch)
                if cursor == 0:
                    break
            found_bytes = found_bytes[:max_k]

            if not found_bytes:
                return {"keys": [], "prefixes": {}, "count": 0, "truncated": False}

            pipe = r.pipeline(transaction=False)
            for kb in found_bytes:
                pipe.type(kb)
                pipe.ttl(kb)
            meta_raw = pipe.execute()

            items: list[dict[str, Any]] = []
            prefixes: dict[str, int] = {}
            for idx, kb in enumerate(found_bytes):
                k_str = str(_decode_val(kb))
                k_type = str(_decode_val(meta_raw[2 * idx]))
                k_ttl = int(meta_raw[2 * idx + 1])
                prefix = k_str.split(":", 1)[0] if ":" in k_str else "(根级)"
                prefixes[prefix] = prefixes.get(prefix, 0) + 1
                items.append({"key": k_str, "type": k_type, "ttl": k_ttl})

            items.sort(key=lambda x: x["key"])
            return {
                "keys": items,
                "prefixes": dict(sorted(prefixes.items(), key=lambda kv: (-kv[1], kv[0]))),
                "count": len(items),
                "truncated": cursor != 0,
            }
        finally:
            r.close()

    @classmethod
    def inspect_key(
        cls,
        conn_cfg: dict[str, Any],
        key: str,
        *,
        db_override: Optional[int] = None,
    ) -> dict[str, Any]:
        r = cls._client(conn_cfg, db_override)
        try:
            if not r.exists(key):
                raise KeyError(f"Key 不存在或已过期: {key}")
            k_type = str(_decode_val(r.type(key)))
            ttl = int(r.ttl(key))
            val: Any = None
            length = 0

            if k_type == "string":
                raw = r.get(key)
                val = _decode_val(raw)
                length = len(raw) if isinstance(raw, (bytes, str)) else 0
            elif k_type == "hash":
                val = _decode_val(r.hgetall(key))
                length = int(r.hlen(key))
            elif k_type == "list":
                length = int(r.llen(key))
                val = _decode_val(r.lrange(key, 0, 199))
            elif k_type == "set":
                length = int(r.scard(key))
                val = _decode_val(r.smembers(key))
            elif k_type == "zset":
                length = int(r.zcard(key))
                pairs = r.zrange(key, 0, 199, withscores=True)
                val = [{"member": str(_decode_val(m)), "score": float(s)} for m, s in pairs]
            elif k_type == "stream":
                length = int(r.xlen(key))
                entries = r.xrange(key, count=100)
                val = [{"id": str(_decode_val(eid)), "fields": _decode_val(fdict)} for eid, fdict in entries]
            else:
                val = f"<不支持直接预览的数据类型: {k_type}>"

            pretty = ""
            if k_type == "string" and isinstance(val, str):
                stripped = val.strip()
                if stripped.startswith(("{", "[")):
                    try:
                        pretty = json.dumps(json.loads(stripped), ensure_ascii=False, indent=2)
                    except Exception:
                        pretty = val
                else:
                    pretty = val
            else:
                pretty = json.dumps(val, ensure_ascii=False, indent=2)

            return {
                "key": key,
                "type": k_type,
                "ttl": ttl,
                "length": length,
                "value": val,
                "formatted": pretty,
            }
        finally:
            r.close()

    @classmethod
    def save_key(
        cls,
        conn_cfg: dict[str, Any],
        key: str,
        key_type: str,
        content: str,
        *,
        ttl: int = -1,
        db_override: Optional[int] = None,
        read_only: bool = False,
    ) -> dict[str, Any]:
        if read_only:
            raise PermissionError("当前开启了「只读保护」，禁止修改或写入 Key")
        if not (key or "").strip():
            raise ValueError("Key 名称不能为空")

        kt = (key_type or "string").lower()
        r = cls._client(conn_cfg, db_override)
        try:
            if kt == "string":
                if int(ttl) > 0:
                    r.set(key, content, ex=int(ttl))
                elif int(ttl) == -1:
                    r.set(key, content)
                else:
                    r.set(key, content, keepttl=True)
            elif kt == "hash":
                obj = json.loads(content)
                if not isinstance(obj, dict) or not obj:
                    raise ValueError("Hash 内容须为非空 JSON 对象，如 {\"field\": \"value\"}")
                pipe = r.pipeline(transaction=True)
                pipe.delete(key)
                pipe.hset(key, mapping={str(k): str(v) for k, v in obj.items()})
                if int(ttl) > 0:
                    pipe.expire(key, int(ttl))
                elif int(ttl) == -1:
                    pipe.persist(key)
                pipe.execute()
            elif kt == "list":
                arr = json.loads(content)
                if not isinstance(arr, list) or not arr:
                    raise ValueError("List 内容须为非空 JSON 数组，如 [\"a\", \"b\"]")
                pipe = r.pipeline(transaction=True)
                pipe.delete(key)
                pipe.rpush(key, *[str(x) for x in arr])
                if int(ttl) > 0:
                    pipe.expire(key, int(ttl))
                elif int(ttl) == -1:
                    pipe.persist(key)
                pipe.execute()
            elif kt == "set":
                arr = json.loads(content)
                if not isinstance(arr, list) or not arr:
                    raise ValueError("Set 内容须为非空 JSON 数组，如 [\"a\", \"b\"]")
                pipe = r.pipeline(transaction=True)
                pipe.delete(key)
                pipe.sadd(key, *[str(x) for x in arr])
                if int(ttl) > 0:
                    pipe.expire(key, int(ttl))
                elif int(ttl) == -1:
                    pipe.persist(key)
                pipe.execute()
            elif kt == "zset":
                arr = json.loads(content)
                if not isinstance(arr, list) or not arr:
                    raise ValueError("ZSet 内容须为 JSON 数组，如 [{\"member\": \"a\", \"score\": 1.0}]")
                mapping = {str(it["member"]): float(it["score"]) for it in arr}
                pipe = r.pipeline(transaction=True)
                pipe.delete(key)
                pipe.zadd(key, mapping)
                if int(ttl) > 0:
                    pipe.expire(key, int(ttl))
                elif int(ttl) == -1:
                    pipe.persist(key)
                pipe.execute()
            else:
                raise ValueError(f"不支持写入类型: {kt}")

            return {"ok": True, "key": key, "type": kt, "ttl": int(r.ttl(key))}
        finally:
            r.close()

    @classmethod
    def delete_key(
        cls,
        conn_cfg: dict[str, Any],
        key: str,
        *,
        db_override: Optional[int] = None,
        read_only: bool = False,
    ) -> int:
        if read_only:
            raise PermissionError("当前开启了「只读保护」，禁止删除 Key")
        r = cls._client(conn_cfg, db_override)
        try:
            return int(r.delete(key))
        finally:
            r.close()

    @classmethod
    def execute_command(
        cls,
        conn_cfg: dict[str, Any],
        raw_command: str,
        *,
        db_override: Optional[int] = None,
        read_only: bool = True,
    ) -> dict[str, Any]:
        parts = shlex.split((raw_command or "").strip())
        if not parts:
            raise ValueError("请输入 Redis 命令（如 INFO server 或 GET mykey）")
        cmd_upper = parts[0].upper()
        if read_only:
            if cmd_upper in _READONLY_REDIS_SUBCMDS:
                sub = parts[1].upper() if len(parts) >= 2 else ""
                if sub not in _READONLY_REDIS_SUBCMDS[cmd_upper]:
                    raise PermissionError(f"当前处于「只读保护」模式，已拦截子命令: {cmd_upper} {sub}".strip())
            elif cmd_upper not in _READONLY_REDIS_CMDS:
                raise PermissionError(f"当前处于「只读保护」模式，已拦截写/管理命令: {cmd_upper}")

        t0 = time.perf_counter()
        r = cls._client(conn_cfg, db_override)
        try:
            resp = r.execute_command(*parts)
            decoded = _decode_val(resp)
            if cmd_upper == "PING" and decoded is True:
                decoded = "PONG"
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "command": " ".join(parts),
                "result": decoded,
                "elapsed_ms": ms,
            }
        finally:
            r.close()

    @staticmethod
    def format_cli_result(val: Any) -> str:
        """将 Redis 返回值格式化为接近原生 redis-cli 的高可读终端输出。"""
        if val is None:
            return "(nil)"
        if isinstance(val, bool):
            return "OK" if val else "(false)"
        if isinstance(val, int):
            return f"(integer) {val}"
        if isinstance(val, str):
            stripped = val.strip()
            if (stripped.startswith("{") and stripped.endswith("}")) or (
                stripped.startswith("[") and stripped.endswith("]")
            ):
                try:
                    return json.dumps(json.loads(stripped), ensure_ascii=False, indent=2)
                except Exception:
                    pass
            return val
        if isinstance(val, list):
            if not val:
                return "(empty array)"
            if all(isinstance(x, (str, int, float, type(None))) for x in val):
                width = len(str(len(val)))
                lines = []
                for i, item in enumerate(val, 1):
                    disp = "(nil)" if item is None else (f'"{item}"' if isinstance(item, str) else str(item))
                    lines.append(f"{i:>{width}}) {disp}")
                return "\n".join(lines)
            return json.dumps(val, ensure_ascii=False, indent=2)
        if isinstance(val, dict):
            if not val:
                return "(empty map)"
            return json.dumps(val, ensure_ascii=False, indent=2)
        return str(val)

    @classmethod
    def execute_session_commands(
        cls,
        conn_cfg: dict[str, Any],
        raw_text: str,
        *,
        current_db: int = 0,
        read_only: bool = True,
    ) -> dict[str, Any]:
        """在同一持久连接上下文中顺序执行单行或多行 Redis 命令，并追踪 SELECT <db> 切库状态。"""
        lines = [
            ln.strip()
            for ln in (raw_text or "").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        if not lines:
            raise ValueError("请输入 Redis 命令（如 PING / HGETALL user:1 / SELECT 2）")

        active_db = int(current_db)
        switched_db: Optional[int] = None
        entries: list[dict[str, Any]] = []

        r = cls._client(conn_cfg, active_db)
        try:
            for line in lines:
                used_db = active_db
                t0 = time.perf_counter()
                try:
                    parts = shlex.split(line)
                    if not parts:
                        continue
                    cmd_upper = parts[0].upper()
                    if read_only and cmd_upper not in _READONLY_REDIS_CMDS:
                        raise PermissionError(
                            f"(error) READONLY 当前开启了「只读保护」，已拦截写/管理命令 {cmd_upper}"
                        )
                    resp = r.execute_command(*parts)
                    decoded = _decode_val(resp)
                    if cmd_upper == "PING" and decoded is True:
                        decoded = "PONG"
                    if cmd_upper == "SELECT" and len(parts) >= 2:
                        active_db = int(parts[1])
                        switched_db = active_db
                        if decoded is True:
                            decoded = "OK"
                    ms = round((time.perf_counter() - t0) * 1000, 1)
                    entries.append({
                        "ok": True,
                        "db": used_db,
                        "command": " ".join(parts),
                        "result": decoded,
                        "formatted": cls.format_cli_result(decoded),
                        "elapsed_ms": ms,
                    })
                except Exception as exc:
                    ms = round((time.perf_counter() - t0) * 1000, 1)
                    msg = str(exc)
                    if not msg.startswith("(error)"):
                        msg = f"(error) {msg}"
                    entries.append({
                        "ok": False,
                        "db": used_db,
                        "command": line,
                        "result": None,
                        "formatted": msg,
                        "elapsed_ms": ms,
                    })
        finally:
            r.close()

        return {
            "entries": entries,
            "current_db": active_db,
            "switched_db": switched_db,
        }
