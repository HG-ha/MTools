# -*- coding: utf-8 -*-
"""统一数据库管理服务（SQLite / MySQL / MariaDB / PostgreSQL）。

核心能力：
- 本地加密连接库（复用 ConfigService Fernet 机器密钥，磁盘零明文密码）
- 统一测试连接、列举数据库与数据表（行数估算、体积、表注释）
- 分页浏览表数据（支持 WHERE 过滤、指定列排序、只读事务保护）
- 表结构内省（字段明细、主键、外键、索引与完整 CREATE TABLE DDL）
- 安全 SQL 执行（支持只读拦截）与 CSV / JSON / Markdown / SQL INSERT 导出
"""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, Optional

import sqlparse

from services.config_service import ConfigService


ENGINE_META: dict[str, dict[str, Any]] = {
    "mysql": {"label": "MySQL / MariaDB", "default_port": 3306},
    "postgres": {"label": "PostgreSQL", "default_port": 5432},
    "sqlite": {"label": "SQLite 本地文件", "default_port": 0},
}

_WRITE_KEYWORDS = re.compile(
    r"^\s*(?:INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|REPLACE|GRANT|REVOKE|RENAME|VACUUM|ATTACH|DETACH|CALL|DO|COPY|MERGE)\b",
    re.IGNORECASE,
)


def _strip_sql_comments(sql: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", sql or "", flags=re.DOTALL)
    lines = [re.sub(r"--.*$", "", ln) for ln in text.splitlines()]
    return "\n".join(lines).strip()


def split_sql_statements(sql: str) -> list[str]:
    """按 SQL 词法安全切分多条语句（忽略字符串字面量与注释内的分号）。"""
    out: list[str] = []
    for chunk in sqlparse.split(sql or ""):
        raw = chunk.strip()
        if not raw:
            continue
        if not _strip_sql_comments(raw):
            continue
        out.append(raw)
    return out


def is_readonly_sql(sql: str) -> bool:
    """判断 SQL 语句（含多语句脚本）是否为只读查询（拒绝夹带任何写操作）。"""
    stmts = split_sql_statements(sql)
    if not stmts:
        return True
    for raw_stmt in stmts:
        stmt = _strip_sql_comments(raw_stmt)
        if not stmt:
            continue
        if _WRITE_KEYWORDS.match(stmt):
            return False
        if re.match(r"^\s*PRAGMA\s+\w+\s*=", stmt, re.IGNORECASE):
            return False
    return True


def _serialize_cell(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, (datetime, date, dt_time)):
        return val.isoformat(sep=" ") if isinstance(val, datetime) else val.isoformat()
    if isinstance(val, (bytes, bytearray, memoryview)):
        raw = bytes(val)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"<BLOB {len(raw)}B: {raw[:16].hex()}>"
    return str(val)


def _quote_ident(engine: str, name: str) -> str:
    raw = str(name or "").strip()
    if not raw:
        raise ValueError("标识符不能为空")
    if "\x00" in raw:
        raise ValueError("非法标识符")
    if engine == "mysql":
        return "`" + raw.replace("`", "``") + "`"
    return '"' + raw.replace('"', '""') + '"'


class DatabaseManagerService:
    """统一多引擎数据库管理服务（SQLite / MySQL / PostgreSQL）。"""

    def __init__(self, config_service: Optional[ConfigService] = None, store_path: Optional[Path] = None) -> None:
        self.config_service = config_service
        base = config_service.get_data_dir() if config_service else Path.cwd()
        self.store_path = Path(store_path) if store_path else (Path(base) / "db_connections.dat")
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
            out: list[dict[str, Any]] = []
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
        engine = str(data.get("engine") or "mysql").lower()
        if engine not in ENGINE_META:
            raise ValueError(f"不支持的数据库类型: {engine}")
        name = str(data.get("name") or "").strip()
        if engine == "sqlite":
            db_path = str(data.get("file_path") or data.get("database") or "").strip()
            if not db_path:
                raise ValueError("请选择或输入 SQLite 数据库文件路径")
            if not name:
                name = f"SQLite · {Path(db_path).name}"
        else:
            host = str(data.get("host") or "").strip()
            if not host:
                raise ValueError("请输入数据库主机地址")
            if not name:
                db_lbl = str(data.get("database") or "").strip()
                name = f"{ENGINE_META[engine]['label'].split()[0]} · {host}" + (f"/{db_lbl}" if db_lbl else "")

        with self._lock:
            cid = str(data.get("id") or "").strip() or uuid.uuid4().hex[:12]
            existing = next((x for x in self._connections if x.get("id") == cid), None)
            pwd = data.get("password")
            if pwd is None and existing:
                pwd = existing.get("password", "")
            record = {
                "id": cid,
                "name": name,
                "engine": engine,
                "host": str(data.get("host") or "127.0.0.1").strip(),
                "port": int(data.get("port") or ENGINE_META[engine]["default_port"] or 0),
                "user": str(data.get("user") or "").strip(),
                "password": str(pwd or ""),
                "database": str(data.get("database") or "").strip(),
                "file_path": str(data.get("file_path") or "").strip(),
                "ssl": bool(data.get("ssl", False)),
            }
            if existing is not None:
                idx = self._connections.index(existing)
                self._connections[idx] = record
            else:
                self._connections.append(record)
            self._save_connections()
            return dict(record)

    def register_quick_sqlite(self, file_path: Path) -> dict[str, Any]:
        """拖入或打开本地 .db 文件时，若已在连接列表则直接复用，否则自动加入。"""
        resolved = str(Path(file_path).expanduser().resolve())
        with self._lock:
            for item in self._connections:
                if item.get("engine") == "sqlite" and str(item.get("file_path")) == resolved:
                    return dict(item)
        return self.upsert_connection({
            "engine": "sqlite",
            "name": f"SQLite · {Path(resolved).name}",
            "file_path": resolved,
        })

    def delete_connection(self, conn_id: str) -> bool:
        with self._lock:
            before = len(self._connections)
            self._connections = [x for x in self._connections if x.get("id") != conn_id]
            if len(self._connections) != before:
                self._save_connections()
                return True
        return False

    # ── 底层驱动会话管理 ──

    @staticmethod
    @contextmanager
    def _connect(
        conn_cfg: dict[str, Any],
        *,
        database: Optional[str] = None,
        read_only: bool = True,
    ) -> Iterator[tuple[str, Any]]:
        engine = str(conn_cfg.get("engine") or "sqlite").lower()
        target_db = (database if database is not None else conn_cfg.get("database")) or ""

        if engine == "sqlite":
            raw_p = str(conn_cfg.get("file_path") or conn_cfg.get("database") or "").strip()
            if not raw_p:
                raise ValueError("未指定 SQLite 文件路径")
            p = Path(raw_p).expanduser()
            if read_only:
                if not p.is_file():
                    raise FileNotFoundError(f"SQLite 文件不存在: {p}")
                conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=6.0)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(str(p), timeout=6.0)
            try:
                yield "sqlite", conn
            finally:
                conn.close()
            return

        if engine == "mysql":
            import ssl as _ssl
            import pymysql

            ssl_ctx = _ssl.create_default_context() if conn_cfg.get("ssl") else None
            conn = pymysql.connect(
                host=str(conn_cfg.get("host") or "127.0.0.1"),
                port=int(conn_cfg.get("port") or 3306),
                user=str(conn_cfg.get("user") or "root"),
                password=str(conn_cfg.get("password") or ""),
                database=target_db or None,
                charset="utf8mb4",
                connect_timeout=6,
                read_timeout=15,
                write_timeout=15,
                autocommit=not read_only,
                ssl=ssl_ctx,
            )
            try:
                if read_only:
                    with conn.cursor() as cur:
                        cur.execute("SET SESSION TRANSACTION READ ONLY")
                yield "mysql", conn
            finally:
                conn.close()
            return

        if engine == "postgres":
            import ssl as _ssl
            import pg8000.dbapi

            ssl_ctx = _ssl.create_default_context() if conn_cfg.get("ssl") else None
            conn = pg8000.dbapi.connect(
                host=str(conn_cfg.get("host") or "127.0.0.1"),
                port=int(conn_cfg.get("port") or 5432),
                user=str(conn_cfg.get("user") or "postgres"),
                password=str(conn_cfg.get("password") or ""),
                database=target_db or "postgres",
                timeout=6,
                ssl_context=ssl_ctx,
            )
            conn.autocommit = True
            try:
                if read_only:
                    cur = conn.cursor()
                    cur.execute("SET default_transaction_read_only = on")
                    cur.close()
                yield "postgres", conn
            finally:
                conn.close()
            return

        raise ValueError(f"不支持的数据库引擎: {engine}")

    # ── 元数据、表浏览、表结构与 SQL 查询 ──

    @classmethod
    def test_connection(cls, conn_cfg: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        with cls._connect(conn_cfg, read_only=True) as (engine, conn):
            cur = conn.cursor()
            if engine == "sqlite":
                cur.execute("SELECT sqlite_version()")
                ver = f"SQLite {cur.fetchone()[0]}"
                cur.execute("SELECT COUNT(*) FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'")
                tcnt = int(cur.fetchone()[0])
                db_name = Path(str(conn_cfg.get("file_path") or conn_cfg.get("database") or "")).name
            elif engine == "mysql":
                cur.execute("SELECT VERSION(), DATABASE()")
                v_row = cur.fetchone()
                ver = f"MySQL {v_row[0]}"
                db_name = v_row[1] or "(未选库)"
                tcnt = 0
                if v_row[1]:
                    cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE()")
                    tcnt = int(cur.fetchone()[0])
            else:
                cur.execute("SELECT version(), current_database()")
                v_row = cur.fetchone()
                ver = str(v_row[0]).split(",")[0]
                db_name = str(v_row[1])
                cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public'")
                tcnt = int(cur.fetchone()[0])
            cur.close()
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "ok": True,
            "engine": engine,
            "version": ver,
            "database": db_name,
            "table_count": tcnt,
            "latency_ms": ms,
        }

    @classmethod
    def list_databases(cls, conn_cfg: dict[str, Any]) -> list[str]:
        engine = str(conn_cfg.get("engine") or "sqlite").lower()
        if engine == "sqlite":
            return ["main"]
        with cls._connect(conn_cfg, database=conn_cfg.get("database") or None, read_only=True) as (eng, conn):
            cur = conn.cursor()
            if eng == "mysql":
                cur.execute("SHOW DATABASES")
                dbs = [str(r[0]) for r in cur.fetchall()]
            else:
                cur.execute("SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY datname")
                dbs = [str(r[0]) for r in cur.fetchall()]
            cur.close()
            return dbs

    @classmethod
    def list_tables(cls, conn_cfg: dict[str, Any], database: Optional[str] = None) -> list[dict[str, Any]]:
        with cls._connect(conn_cfg, database=database, read_only=True) as (engine, conn):
            cur = conn.cursor()
            out: list[dict[str, Any]] = []
            if engine == "sqlite":
                cur.execute(
                    "SELECT name, type FROM sqlite_master "
                    "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY type ASC, name ASC"
                )
                items = cur.fetchall()
                for name, kind in items:
                    rows_est = 0
                    if kind == "table":
                        try:
                            cur.execute(f"SELECT COUNT(*) FROM {_quote_ident('sqlite', name)}")
                            rows_est = int(cur.fetchone()[0])
                        except Exception:
                            rows_est = 0
                    out.append({
                        "name": str(name),
                        "kind": str(kind).upper(),
                        "rows": rows_est,
                        "size_bytes": 0,
                        "engine": "SQLite",
                        "comment": "",
                    })
            elif engine == "mysql":
                cur.execute("SELECT DATABASE()")
                cur_db = (cur.fetchone() or [None])[0]
                target_db = database or cur_db
                if not target_db:
                    cur.close()
                    return []
                cur.execute(
                    "SELECT TABLE_NAME, TABLE_TYPE, COALESCE(TABLE_ROWS, 0), "
                    "COALESCE(DATA_LENGTH + INDEX_LENGTH, 0), COALESCE(ENGINE, ''), COALESCE(TABLE_COMMENT, '') "
                    "FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s "
                    "ORDER BY TABLE_TYPE ASC, TABLE_NAME ASC",
                    (target_db,),
                )
                for name, ttype, rows_est, sz, eng_name, comment in cur.fetchall():
                    out.append({
                        "name": str(name),
                        "kind": "VIEW" if "VIEW" in str(ttype).upper() else "TABLE",
                        "rows": int(rows_est or 0),
                        "size_bytes": int(sz or 0),
                        "engine": str(eng_name or ""),
                        "comment": str(comment or ""),
                    })
            else:
                cur.execute(
                    "SELECT c.relname, "
                    "CASE WHEN c.relkind = 'v' THEN 'VIEW' WHEN c.relkind = 'm' THEN 'MATVIEW' ELSE 'TABLE' END AS kind, "
                    "GREATEST(c.reltuples::bigint, 0) AS row_est, "
                    "pg_total_relation_size(c.oid) AS sz, "
                    "COALESCE(obj_description(c.oid), '') AS comment "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') "
                    "ORDER BY kind ASC, c.relname ASC"
                )
                for name, kind, rows_est, sz, comment in cur.fetchall():
                    out.append({
                        "name": str(name),
                        "kind": str(kind),
                        "rows": int(rows_est or 0),
                        "size_bytes": int(sz or 0),
                        "engine": "PostgreSQL",
                        "comment": str(comment or ""),
                    })
            cur.close()
            return out

    @classmethod
    def browse_table(
        cls,
        conn_cfg: dict[str, Any],
        table_name: str,
        *,
        database: Optional[str] = None,
        where: str = "",
        order_by: str = "",
        order_desc: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        clean_where = (where or "").strip().rstrip(";")
        if clean_where and not is_readonly_sql(f"SELECT 1 WHERE {clean_where}"):
            raise ValueError("WHERE 过滤条件包含不允许的关键字")
        if ";" in clean_where:
            raise ValueError("WHERE 过滤条件不允许包含分号")

        lim = max(1, min(int(limit), 1000))
        off = max(0, int(offset))
        t0 = time.perf_counter()

        with cls._connect(conn_cfg, database=database, read_only=True) as (engine, conn):
            qtbl = _quote_ident(engine, table_name)
            where_clause = f" WHERE {clean_where}" if clean_where else ""
            order_clause = ""
            if (order_by or "").strip():
                order_clause = f" ORDER BY {_quote_ident(engine, order_by)} {'DESC' if order_desc else 'ASC'}"

            sql = f"SELECT * FROM {qtbl}{where_clause}{order_clause} LIMIT {lim} OFFSET {off}"
            count_sql = f"SELECT COUNT(*) FROM {qtbl}{where_clause}"

            cur = conn.cursor()
            total_count = 0
            try:
                cur.execute(count_sql)
                total_count = int(cur.fetchone()[0])
            except Exception:
                total_count = -1

            cur.execute(sql)
            cols = [str(desc[0]) for desc in (cur.description or [])]
            raw_rows = cur.fetchall()
            cur.close()

        rows = [[_serialize_cell(v) for v in r] for r in raw_rows]
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "table": table_name,
            "columns": cols,
            "rows": rows,
            "row_count": len(rows),
            "total_count": total_count,
            "limit": lim,
            "offset": off,
            "elapsed_ms": ms,
            "sql": sql,
        }

    @classmethod
    def inspect_table(
        cls,
        conn_cfg: dict[str, Any],
        table_name: str,
        *,
        database: Optional[str] = None,
    ) -> dict[str, Any]:
        with cls._connect(conn_cfg, database=database, read_only=True) as (engine, conn):
            cur = conn.cursor()
            columns: list[dict[str, Any]] = []
            indexes: list[dict[str, Any]] = []
            foreign_keys: list[dict[str, Any]] = []
            ddl = ""

            if engine == "sqlite":
                qtbl = _quote_ident("sqlite", table_name)
                cur.execute(f"PRAGMA table_info({qtbl})")
                for cid, cname, ctype, notnull, dflt, pk in cur.fetchall():
                    columns.append({
                        "name": str(cname),
                        "type": str(ctype or "ANY"),
                        "nullable": not bool(notnull),
                        "default": "" if dflt is None else str(dflt),
                        "pk": bool(pk),
                        "extra": "PRIMARY KEY" if pk else "",
                        "comment": "",
                    })
                cur.execute(f"PRAGMA index_list({qtbl})")
                for _, idx_name, is_unique, *_ in cur.fetchall():
                    cur.execute(f"PRAGMA index_info({_quote_ident('sqlite', idx_name)})")
                    idx_cols = [str(r[2]) for r in cur.fetchall()]
                    indexes.append({
                        "name": str(idx_name),
                        "unique": bool(is_unique),
                        "columns": idx_cols,
                    })
                cur.execute(f"PRAGMA foreign_key_list({qtbl})")
                for fk_row in cur.fetchall():
                    foreign_keys.append({
                        "column": str(fk_row[3]),
                        "ref_table": str(fk_row[2]),
                        "ref_column": str(fk_row[4]),
                    })
                cur.execute("SELECT sql FROM sqlite_master WHERE name = ? AND sql IS NOT NULL", (table_name,))
                ddl_rows = [str(r[0]) for r in cur.fetchall() if r and r[0]]
                cur.execute("SELECT sql FROM sqlite_master WHERE tbl_name = ? AND type = 'index' AND sql IS NOT NULL", (table_name,))
                ddl_rows.extend(str(r[0]) for r in cur.fetchall() if r and r[0])
                ddl = ";\n\n".join(s.rstrip(";") for s in ddl_rows) + (";" if ddl_rows else "")

            elif engine == "mysql":
                cur.execute("SELECT DATABASE()")
                target_db = database or (cur.fetchone() or [None])[0]
                cur.execute(
                    "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_KEY, EXTRA, COLUMN_COMMENT "
                    "FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION",
                    (target_db, table_name),
                )
                for cname, ctype, is_null, dflt, ckey, extra, comment in cur.fetchall():
                    columns.append({
                        "name": str(cname),
                        "type": str(ctype),
                        "nullable": str(is_null).upper() == "YES",
                        "default": "" if dflt is None else str(dflt),
                        "pk": str(ckey).upper() == "PRI",
                        "extra": str(extra or ""),
                        "comment": str(comment or ""),
                    })
                qtbl = _quote_ident("mysql", table_name)
                cur.execute(f"SHOW INDEX FROM {qtbl}")
                idx_map: dict[str, dict[str, Any]] = {}
                for row in cur.fetchall():
                    non_unique = int(row[1])
                    key_name = str(row[2])
                    col_name = str(row[4])
                    entry = idx_map.setdefault(key_name, {"name": key_name, "unique": non_unique == 0, "columns": []})
                    entry["columns"].append(col_name)
                indexes = list(idx_map.values())

                cur.execute(
                    "SELECT COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME "
                    "FROM information_schema.KEY_COLUMN_USAGE "
                    "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND REFERENCED_TABLE_NAME IS NOT NULL",
                    (target_db, table_name),
                )
                for col_n, ref_t, ref_c in cur.fetchall():
                    foreign_keys.append({"column": str(col_n), "ref_table": str(ref_t), "ref_column": str(ref_c)})

                cur.execute(f"SHOW CREATE TABLE {qtbl}")
                cr = cur.fetchone()
                ddl = str(cr[1]) + ";" if cr and len(cr) > 1 else ""

            else:
                cur.execute(
                    "SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), "
                    "NOT a.attnotnull AS nullable, "
                    "COALESCE(pg_get_expr(ad.adbin, ad.adrelid), '') AS dflt, "
                    "COALESCE(col_description(a.attrelid, a.attnum), '') AS comment, "
                    "EXISTS ("
                    "  SELECT 1 FROM pg_index i WHERE i.indrelid = a.attrelid AND i.indisprimary AND a.attnum = ANY(i.indkey)"
                    ") AS is_pk "
                    "FROM pg_attribute a "
                    "JOIN pg_class c ON c.oid = a.attrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum "
                    "WHERE n.nspname = 'public' AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped "
                    "ORDER BY a.attnum",
                    (table_name,),
                )
                for cname, ctype, nullable, dflt, comment, is_pk in cur.fetchall():
                    columns.append({
                        "name": str(cname),
                        "type": str(ctype),
                        "nullable": bool(nullable),
                        "default": str(dflt or ""),
                        "pk": bool(is_pk),
                        "extra": "PRIMARY KEY" if is_pk else "",
                        "comment": str(comment or ""),
                    })
                cur.execute(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename = %s",
                    (table_name,),
                )
                idx_defs: list[str] = []
                for iname, idef in cur.fetchall():
                    idx_defs.append(str(idef) + ";")
                    m_cols = re.search(r"\(([^)]+)\)", str(idef))
                    indexes.append({
                        "name": str(iname),
                        "unique": "UNIQUE" in str(idef).upper(),
                        "columns": [x.strip() for x in m_cols.group(1).split(",")] if m_cols else [],
                    })
                cur.execute(
                    "SELECT kcu.column_name, ccu.table_name, ccu.column_name "
                    "FROM information_schema.table_constraints tc "
                    "JOIN information_schema.key_column_usage kcu ON tc.constraint_name = kcu.constraint_name "
                    "JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name = tc.constraint_name "
                    "WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = 'public' AND tc.table_name = %s",
                    (table_name,),
                )
                for col_n, ref_t, ref_c in cur.fetchall():
                    foreign_keys.append({"column": str(col_n), "ref_table": str(ref_t), "ref_column": str(ref_c)})

                col_lines = []
                pks = [c["name"] for c in columns if c["pk"]]
                for c in columns:
                    line = f'    "{c["name"]}" {c["type"]}'
                    if not c["nullable"]:
                        line += " NOT NULL"
                    if c["default"]:
                        line += f" DEFAULT {c['default']}"
                    col_lines.append(line)
                if pks:
                    pk_str = ", ".join(f'"{p}"' for p in pks)
                    col_lines.append(f"    PRIMARY KEY ({pk_str})")
                for fk in foreign_keys:
                    col_lines.append(
                        f'    FOREIGN KEY ("{fk["column"]}") REFERENCES "{fk["ref_table"]}" ("{fk["ref_column"]}")'
                    )
                ddl = f'CREATE TABLE "{table_name}" (\n' + ",\n".join(col_lines) + "\n);"
                if idx_defs:
                    ddl += "\n\n" + "\n".join(idx_defs)

            cur.close()
            return {
                "table": table_name,
                "engine": engine,
                "columns": columns,
                "indexes": indexes,
                "foreign_keys": foreign_keys,
                "ddl": ddl,
            }

    @classmethod
    def execute_sql(
        cls,
        conn_cfg: dict[str, Any],
        sql: str,
        *,
        database: Optional[str] = None,
        read_only: bool = True,
        max_rows: int = 500,
    ) -> dict[str, Any]:
        cleaned = (sql or "").strip()
        if not cleaned:
            raise ValueError("SQL 语句不能为空")
        stmts = split_sql_statements(cleaned)
        if not stmts:
            raise ValueError("未检测到可执行 SQL 语句（仅包含注释）")
        if read_only and not is_readonly_sql(cleaned):
            raise PermissionError("当前处于「只读保护」模式，已拦截写入或结构变更 SQL（如需执行请先关闭顶部只读开关）")

        t0 = time.perf_counter()
        active_db = database
        switched_db: Optional[str] = None
        last_cols: list[str] = []
        last_rows: list[list[Any]] = []
        has_query_result = False
        total_affected = 0
        row_cap = max(1, min(int(max_rows), 5000))
        use_pat = re.compile(r"^\s*(?:USE|\\c)\s+[`\"\[]?([A-Za-z0-9_$.-]+)[`\"\]]?\s*;?\s*$", re.IGNORECASE)

        with cls._connect(conn_cfg, database=active_db, read_only=read_only) as (engine, conn):
            cur = conn.cursor()
            try:
                for stmt in stmts:
                    stripped_stmt = _strip_sql_comments(stmt)
                    m_use = use_pat.match(stripped_stmt)
                    if m_use:
                        target_db = m_use.group(1)
                        if engine == "mysql":
                            cur.execute(f"USE {_quote_ident('mysql', target_db)}")
                            active_db = target_db
                            switched_db = target_db
                            continue
                        elif engine == "postgres":
                            # PostgreSQL 跨库需重连目标库；更新会话目标库供后续语句或视图同步
                            active_db = target_db
                            switched_db = target_db
                            continue
                    cur.execute(stmt)
                    if cur.description is not None:
                        has_query_result = True
                        last_cols = [str(d[0]) for d in cur.description]
                        fetched = cur.fetchmany(row_cap)
                        last_rows = [[_serialize_cell(v) for v in r] for r in fetched]
                    else:
                        cnt = int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)
                        total_affected += cnt
            finally:
                cur.close()
            if not read_only and hasattr(conn, "commit"):
                conn.commit()

        ms = round((time.perf_counter() - t0) * 1000, 1)
        if has_query_result:
            return {
                "is_query": True,
                "columns": last_cols,
                "rows": last_rows,
                "row_count": len(last_rows),
                "affected_rows": total_affected,
                "statement_count": len(stmts),
                "switched_database": switched_db,
                "elapsed_ms": ms,
            }
        return {
            "is_query": False,
            "columns": [],
            "rows": [],
            "row_count": 0,
            "affected_rows": total_affected,
            "statement_count": len(stmts),
            "switched_database": switched_db,
            "elapsed_ms": ms,
        }

    @staticmethod
    def export_rows(
        columns: list[str],
        rows: list[list[Any]],
        fmt: str = "csv",
        *,
        table_name: str = "export_table",
    ) -> str:
        target = (fmt or "csv").lower()
        if target == "json":
            records = [dict(zip(columns, r)) for r in rows]
            return json.dumps(records, ensure_ascii=False, indent=2)
        if target == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(columns)
            for r in rows:
                writer.writerow(["" if v is None else v for v in r])
            return buf.getvalue()
        if target in ("md", "markdown"):
            if not columns:
                return ""
            hdr = "| " + " | ".join(str(c).replace("|", "\\|") for c in columns) + " |"
            sep = "| " + " | ".join("---" for _ in columns) + " |"
            body = [
                "| " + " | ".join(("NULL" if v is None else str(v)).replace("\n", " ").replace("|", "\\|") for v in r) + " |"
                for r in rows
            ]
            return "\n".join([hdr, sep, *body])
        if target == "sql":
            if not columns:
                return ""
            col_sql = ", ".join(f'"{c}"' for c in columns)
            lines = []
            for r in rows:
                vals = []
                for v in r:
                    if v is None:
                        vals.append("NULL")
                    elif isinstance(v, bool):
                        vals.append("1" if v else "0")
                    elif isinstance(v, (int, float)):
                        vals.append(str(v))
                    else:
                        s = str(v).replace("'", "''")
                        vals.append(f"'{s}'")
                lines.append(f'INSERT INTO "{table_name}" ({col_sql}) VALUES ({", ".join(vals)});')
            return "\n".join(lines)
        raise ValueError(f"不支持的导出格式: {fmt}")
