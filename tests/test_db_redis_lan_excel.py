# -*- coding: utf-8 -*-
"""端到端实测：数据库管理 (SQLite/MySQL/PG)、Redis 管理 (真实 TCP RESP2)、局域网快传 (真实 HTTP) 与 Excel 工具。"""

from __future__ import annotations

import asyncio
import json
import socketserver
import sqlite3
import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
import flet as ft

from services.config_service import ConfigService
from services.database_manager_service import DatabaseManagerService, is_readonly_sql
from services.excel_service import ExcelService
from services.lan_transfer_service import LanTransferService
from services.redis_manager_service import RedisManagerService
from views.dev_tools.redis_manager_view import RedisManagerView
from views.dev_tools.sqlite_viewer_view import DatabaseManagerView, SqliteViewerView
from views.others.excel_tool_view import ExcelToolView
from views.others.lan_transfer_view import LanTransferView


# ── 轻量级真实 TCP RESP2 测试服务器（让 redis-py 走真实 Socket 端到端通信）──


def _encode_resp(val) -> bytes:
    if val is None:
        return b"$-1\r\n"
    if isinstance(val, bool):
        return f":{1 if val else 0}\r\n".encode()
    if isinstance(val, int):
        return f":{val}\r\n".encode()
    if isinstance(val, bytes):
        return f"${len(val)}\r\n".encode() + val + b"\r\n"
    if isinstance(val, str):
        b = val.encode("utf-8")
        return f"${len(b)}\r\n".encode() + b + b"\r\n"
    if isinstance(val, (list, tuple)):
        out = [f"*{len(val)}\r\n".encode()]
        for item in val:
            out.append(_encode_resp(item))
        return b"".join(out)
    return _encode_resp(str(val))


class _MiniRedisStore:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.data: dict[str, tuple[str, object]] = {
            "user:1001": ("string", '{"id": 1001, "name": "Alice", "role": "admin"}'),
            "user:1002": ("hash", {"name": "Bob", "dept": "AI"}),
            "queue:tasks": ("list", ["job_1", "job_2"]),
            "tags:hot": ("set", {"python", "flet"}),
            "rank:score": ("zset", {"Alice": 99.5, "Bob": 88.0}),
        }
        self.ttls: dict[str, int] = {"user:1001": 3600}


class _MiniRedisServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True

    def __init__(self) -> None:
        self.store = _MiniRedisStore()
        super().__init__(("127.0.0.1", 0), _MiniRedisHandler)


class _MiniRedisHandler(socketserver.StreamRequestHandler):
    def _read_resp(self):
        line = self.rfile.readline()
        if not line:
            return None
        prefix = line[:1]
        payload = line[1:-2]
        if prefix == b"*":
            cnt = int(payload)
            return [self._read_resp() for _ in range(cnt)]
        if prefix == b"$":
            ln = int(payload)
            if ln < 0:
                return None
            data = self.rfile.read(ln)
            self.rfile.read(2)
            return data.decode("utf-8")
        return payload.decode("utf-8")

    def handle(self) -> None:
        store: _MiniRedisStore = self.server.store  # type: ignore[attr-defined]
        while True:
            cmd_arr = self._read_resp()
            if not cmd_arr:
                break
            cmd = str(cmd_arr[0]).upper()
            args = cmd_arr[1:]
            with store.lock:
                if cmd in ("AUTH", "CLIENT", "COMMAND", "HELLO"):
                    if cmd == "HELLO":
                        self.wfile.write(b"-ERR unknown command 'HELLO'\r\n")
                    else:
                        self.wfile.write(b"+OK\r\n")
                elif cmd == "SELECT":
                    self.wfile.write(b"+OK\r\n")
                elif cmd == "PING":
                    self.wfile.write(b"+PONG\r\n")
                elif cmd == "DBSIZE":
                    self.wfile.write(_encode_resp(len(store.data)))
                elif cmd == "INFO":
                    info_txt = (
                        "# Server\r\nredis_version:7.2.4\r\nredis_mode:standalone\r\nos:Darwin\r\nuptime_in_days:12\r\n"
                        "# Clients\r\nconnected_clients:4\r\n"
                        "# Memory\r\nused_memory_human:2.45M\r\nused_memory_peak_human:4.10M\r\n"
                        "# Stats\r\nkeyspace_hits:900\r\nkeyspace_misses:100\r\ninstantaneous_ops_per_sec:35\r\n"
                        f"# Keyspace\r\ndb0:keys={len(store.data)},expires=1,avg_ttl=3600\r\n"
                    )
                    self.wfile.write(_encode_resp(info_txt))
                elif cmd == "SCAN":
                    pat = "*"
                    for i, a in enumerate(args):
                        if str(a).upper() == "MATCH" and i + 1 < len(args):
                            pat = str(args[i + 1])
                    import fnmatch
                    matched = [k for k in store.data.keys() if fnmatch.fnmatch(k, pat)]
                    self.wfile.write(_encode_resp(["0", matched]))
                elif cmd == "EXISTS":
                    self.wfile.write(_encode_resp(1 if args[0] in store.data else 0))
                elif cmd == "TYPE":
                    t = store.data.get(args[0], ("none", None))[0]
                    self.wfile.write(f"+{t}\r\n".encode())
                elif cmd == "TTL":
                    k = args[0]
                    self.wfile.write(_encode_resp(-2 if k not in store.data else store.ttls.get(k, -1)))
                elif cmd == "EXPIRE":
                    store.ttls[args[0]] = int(args[1])
                    self.wfile.write(_encode_resp(1))
                elif cmd == "PERSIST":
                    store.ttls.pop(args[0], None)
                    self.wfile.write(_encode_resp(1))
                elif cmd == "GET":
                    t, v = store.data.get(args[0], ("none", None))
                    self.wfile.write(_encode_resp(v if t == "string" else None))
                elif cmd == "SET":
                    store.data[args[0]] = ("string", str(args[1]))
                    self.wfile.write(b"+OK\r\n")
                elif cmd == "DEL":
                    removed = sum(1 for k in args if store.data.pop(k, None) is not None)
                    for k in args:
                        store.ttls.pop(k, None)
                    self.wfile.write(_encode_resp(removed))
                elif cmd == "HGETALL":
                    _, d = store.data.get(args[0], ("hash", {}))
                    flat = []
                    for fk, fv in dict(d).items():
                        flat.extend([fk, fv])
                    self.wfile.write(_encode_resp(flat))
                elif cmd == "HLEN":
                    _, d = store.data.get(args[0], ("hash", {}))
                    self.wfile.write(_encode_resp(len(dict(d))))
                elif cmd == "HSET":
                    k = args[0]
                    _, cur = store.data.get(k, ("hash", {}))
                    d = dict(cur) if isinstance(cur, dict) else {}
                    for i in range(1, len(args) - 1, 2):
                        d[str(args[i])] = str(args[i + 1])
                    store.data[k] = ("hash", d)
                    self.wfile.write(_encode_resp(len(args) // 2))
                elif cmd == "LLEN":
                    _, arr = store.data.get(args[0], ("list", []))
                    self.wfile.write(_encode_resp(len(list(arr))))
                elif cmd == "LRANGE":
                    _, arr = store.data.get(args[0], ("list", []))
                    self.wfile.write(_encode_resp(list(arr)))
                elif cmd == "RPUSH":
                    k = args[0]
                    _, cur = store.data.get(k, ("list", []))
                    arr = list(cur) if isinstance(cur, list) else []
                    arr.extend(str(x) for x in args[1:])
                    store.data[k] = ("list", arr)
                    self.wfile.write(_encode_resp(len(arr)))
                elif cmd == "SCARD":
                    _, st = store.data.get(args[0], ("set", set()))
                    self.wfile.write(_encode_resp(len(st)))
                elif cmd == "SMEMBERS":
                    _, st = store.data.get(args[0], ("set", set()))
                    self.wfile.write(_encode_resp(sorted(st)))
                elif cmd == "SADD":
                    k = args[0]
                    _, cur = store.data.get(k, ("set", set()))
                    st = set(cur) if isinstance(cur, set) else set()
                    st.update(str(x) for x in args[1:])
                    store.data[k] = ("set", st)
                    self.wfile.write(_encode_resp(len(args) - 1))
                elif cmd == "ZCARD":
                    _, zs = store.data.get(args[0], ("zset", {}))
                    self.wfile.write(_encode_resp(len(dict(zs))))
                elif cmd == "ZRANGE":
                    _, zs = store.data.get(args[0], ("zset", {}))
                    items = sorted(dict(zs).items(), key=lambda kv: kv[1])
                    if any(str(a).upper() == "WITHSCORES" for a in args):
                        flat = []
                        for m, sc in items:
                            flat.extend([m, str(sc)])
                        self.wfile.write(_encode_resp(flat))
                    else:
                        self.wfile.write(_encode_resp([m for m, _ in items]))
                elif cmd == "ZADD":
                    k = args[0]
                    _, cur = store.data.get(k, ("zset", {}))
                    zs = dict(cur) if isinstance(cur, dict) else {}
                    for i in range(1, len(args) - 1, 2):
                        zs[str(args[i + 1])] = float(args[i])
                    store.data[k] = ("zset", zs)
                    self.wfile.write(_encode_resp((len(args) - 1) // 2))
                else:
                    self.wfile.write(f"-ERR unsupported {cmd}\r\n".encode())
            self.wfile.flush()


class _FakeAsyncPage:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.overlay = []
        self.dialogs = []
        self.theme_mode = ft.ThemeMode.DARK
        self.tasks: list[asyncio.Task] = []

    def update(self) -> None:
        pass

    def show_dialog(self, dlg) -> None:
        self.dialogs.append(dlg)

    def pop_dialog(self) -> None:
        if self.dialogs:
            self.dialogs.pop()

    def run_task(self, fn, *args, **kwargs):
        t = self._loop.create_task(fn(*args, **kwargs))
        self.tasks.append(t)
        return t

    async def drain(self) -> None:
        while self.tasks:
            batch = list(self.tasks)
            self.tasks.clear()
            for t in batch:
                await t


def _temp_cfg(tmp_path: Path) -> ConfigService:
    cfg = ConfigService()
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "out").mkdir(parents=True, exist_ok=True)
    cfg.get_data_dir = lambda: tmp_path / "data"
    cfg.get_output_dir = lambda: tmp_path / "out"
    return cfg


def test_database_manager_sqlite_mysql_postgres_and_encryption(tmp_path: Path) -> None:
    cfg = _temp_cfg(tmp_path)
    svc = DatabaseManagerService(cfg)

    # 1. 本地加密凭据验证（磁盘绝无明文密码）
    saved = svc.upsert_connection({
        "engine": "mysql",
        "name": "Prod MySQL",
        "host": "10.0.0.12",
        "port": 3306,
        "user": "admin",
        "password": "SuperSecretDbPassword!2026",
        "database": "shop",
    })
    raw_disk = svc.store_path.read_text(encoding="utf-8")
    assert "SuperSecretDbPassword!2026" not in raw_disk
    assert svc.get_connection(saved["id"])["password"] == "SuperSecretDbPassword!2026"
    assert svc.list_connections(mask_secrets=True)[0]["password"] == "******"

    # 2. 真实 SQLite 端到端：表清单、分页筛选排序、表结构内省、只读拦截、四格式导出
    db_file = tmp_path / "demo.db"
    with sqlite3.connect(db_file) as conn:
        conn.executescript(
            """
            CREATE TABLE departments (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
            CREATE TABLE employees (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dept_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                salary REAL DEFAULT 10000,
                FOREIGN KEY (dept_id) REFERENCES departments(id)
            );
            CREATE INDEX idx_emp_dept ON employees(dept_id);
            CREATE VIEW v_high_pay AS SELECT name, salary FROM employees WHERE salary >= 15000;
            INSERT INTO departments VALUES (1, 'AI'), (2, 'Infra');
            INSERT INTO employees (dept_id, name, salary) VALUES (1, 'Alice', 22000), (1, 'Bob', 14000), (2, 'Carol', 18000);
            """
        )

    sq_conn = svc.register_quick_sqlite(db_file)
    t_info = DatabaseManagerService.test_connection(sq_conn)
    assert t_info["ok"] is True and t_info["table_count"] == 3

    tables = DatabaseManagerService.list_tables(sq_conn)
    assert {t["name"] for t in tables} == {"departments", "employees", "v_high_pay"}

    page_res = DatabaseManagerService.browse_table(
        sq_conn, "employees", where="salary >= 15000", order_by="salary", order_desc=True, limit=10, offset=0
    )
    assert page_res["total_count"] == 2
    assert page_res["rows"][0][2] == "Alice"

    schema = DatabaseManagerService.inspect_table(sq_conn, "employees")
    assert any(c["name"] == "id" and c["pk"] for c in schema["columns"])
    assert any(idx["name"] == "idx_emp_dept" for idx in schema["indexes"])
    assert schema["foreign_keys"][0]["ref_table"] == "departments"
    assert "CREATE TABLE employees" in schema["ddl"]

    # 只读保护拦截
    assert is_readonly_sql("SELECT * FROM employees") is True
    assert is_readonly_sql("DELETE FROM employees") is False
    with pytest.raises(PermissionError):
        DatabaseManagerService.execute_sql(sq_conn, "DELETE FROM employees WHERE id = 1", read_only=True)

    # 关闭只读后允许写入
    wr = DatabaseManagerService.execute_sql(
        sq_conn, "INSERT INTO departments VALUES (3, 'Design')", read_only=False
    )
    assert wr["is_query"] is False and wr["affected_rows"] == 1

    # 导出四格式校验
    for fmt, needle in (("csv", "Alice,22000"), ("json", '"Alice"'), ("md", "| Alice |"), ("sql", "INSERT INTO")):
        exported = DatabaseManagerService.export_rows(["name", "salary"], [["Alice", 22000]], fmt=fmt, table_name="emp")
        assert needle in exported

    # 3. MySQL & PostgreSQL 驱动协议适配校验
    with patch("pymysql.connect") as mock_mysql:
        m_conn = MagicMock()
        m_cur = MagicMock()
        m_cur.fetchone.side_effect = [("8.0.36", "shop"), (5,)]
        m_conn.cursor.return_value.__enter__.return_value = m_cur
        m_conn.cursor.return_value = m_cur
        mock_mysql.return_value = m_conn
        res_my = DatabaseManagerService.test_connection(saved)
        assert res_my["ok"] is True and "8.0.36" in res_my["version"]

    with patch("pg8000.dbapi.connect") as mock_pg:
        p_conn = MagicMock()
        p_cur = MagicMock()
        p_cur.fetchone.side_effect = [("PostgreSQL 16.2, arm64", "appdb"), (8,)]
        p_conn.cursor.return_value = p_cur
        mock_pg.return_value = p_conn
        res_pg = DatabaseManagerService.test_connection({"engine": "postgres", "host": "127.0.0.1", "port": 5432, "user": "postgres", "database": "appdb"})
        assert res_pg["ok"] is True and "PostgreSQL 16.2" in res_pg["version"]


def test_redis_manager_real_tcp_resp2_end_to_end(tmp_path: Path) -> None:
    srv = _MiniRedisServer()
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        cfg = _temp_cfg(tmp_path)
        svc = RedisManagerService(cfg)
        conn = svc.upsert_connection({
            "name": "Local Test Redis",
            "host": "127.0.0.1",
            "port": port,
            "password": "redis_secret_pwd_99",
            "db": 0,
        })
        assert "redis_secret_pwd_99" not in svc.store_path.read_text(encoding="utf-8")

        info = RedisManagerService.get_server_info(conn)
        assert info["ok"] is True
        assert info["redis_version"] == "7.2.4"
        assert info["total_keys_in_db"] == 5

        scan_res = RedisManagerService.scan_keys(conn, pattern="*")
        assert scan_res["count"] == 5
        assert scan_res["prefixes"]["user"] == 2

        # Inspect all 5 data structures
        d_str = RedisManagerService.inspect_key(conn, "user:1001")
        assert d_str["type"] == "string" and '"Alice"' in d_str["formatted"] and d_str["ttl"] == 3600
        d_hash = RedisManagerService.inspect_key(conn, "user:1002")
        assert d_hash["type"] == "hash" and d_hash["value"]["dept"] == "AI"
        d_list = RedisManagerService.inspect_key(conn, "queue:tasks")
        assert d_list["type"] == "list" and d_list["value"] == ["job_1", "job_2"]
        d_set = RedisManagerService.inspect_key(conn, "tags:hot")
        assert d_set["type"] == "set" and "flet" in d_set["value"]
        d_zset = RedisManagerService.inspect_key(conn, "rank:score")
        assert d_zset["type"] == "zset" and d_zset["value"][0]["member"] == "Bob"

        # Read-only protection
        with pytest.raises(PermissionError):
            RedisManagerService.save_key(conn, "k1", "string", "v1", read_only=True)
        with pytest.raises(PermissionError):
            RedisManagerService.execute_command(conn, "FLUSHALL", read_only=True)

        # Write & delete when read_only=False
        RedisManagerService.save_key(conn, "cfg:app", "string", '{"ok":true}', ttl=120, read_only=False)
        assert RedisManagerService.inspect_key(conn, "cfg:app")["ttl"] == 120
        assert RedisManagerService.delete_key(conn, "cfg:app", read_only=False) == 1

        cmd_res = RedisManagerService.execute_command(conn, "PING", read_only=True)
        assert cmd_res["result"] == "PONG"
    finally:
        srv.shutdown()
        srv.server_close()


def test_lan_transfer_real_http_bidirectional_and_pin(tmp_path: Path) -> None:
    recv_dir = tmp_path / "recv"
    src_file = tmp_path / "desktop_doc.txt"
    src_file.write_bytes(b"Hello from desktop MTools! " * 500)

    svc = LanTransferService(default_receive_dir=recv_dir)
    svc.add_shared_files([src_file])
    snap = svc.start(receive_dir=recv_dir, port=0, require_pin=True, custom_pin="6789")
    base = f"http://127.0.0.1:{snap['port']}"
    try:
        qr_bytes = LanTransferService.build_qr_png_bytes(snap["qr_url"])
        assert qr_bytes.startswith(b"\x89PNG")

        with httpx.Client(timeout=5.0) as client:
            # Mobile HTML loads
            r_html = client.get(f"{base}/")
            assert r_html.status_code == 200 and "MTools 局域网快传" in r_html.text

            # Blocked without PIN
            assert client.get(f"{base}/api/state").status_code == 401

            # Authenticated state + download desktop file
            r_state = client.get(f"{base}/api/state", headers={"X-Pin": "6789"})
            assert r_state.status_code == 200
            fid = r_state.json()["shared_files"][0]["id"]

            r_dl = client.get(f"{base}/api/download/{fid}?pin=6789")
            assert r_dl.status_code == 200 and r_dl.content == src_file.read_bytes()

            # Upload phone photo to desktop (chunked)
            phone_payload = b"\x89PNG\r\n\x1a\n" + b"X" * 150_000
            r_up = client.post(
                f"{base}/api/upload?name=IMG_2026.PNG",
                headers={"X-Pin": "6789"},
                content=phone_payload,
            )
            assert r_up.status_code == 200
            saved_p = recv_dir / "IMG_2026.PNG"
            assert saved_p.is_file() and saved_p.read_bytes() == phone_payload

            # Shared clipboard both ways
            r_clip = client.post(
                f"{base}/api/clipboard",
                headers={"X-Pin": "6789"},
                json={"text": "验证码 952788"},
            )
            assert r_clip.status_code == 200
            assert svc.get_snapshot()["clipboard"] == "验证码 952788"
    finally:
        svc.stop()


def test_excel_service_preview_convert_merge_and_split(tmp_path: Path) -> None:
    xlsx_a = tmp_path / "sales_q1.xlsx"
    xlsx_b = tmp_path / "sales_q2.xlsx"

    res_a = ExcelService.tabular_to_xlsx(
        "region,owner,amount\n华东,张三,1200\n华北,李四,850\n华东,王五,950",
        xlsx_a,
        sheet_name="Q1销售",
    )
    assert res_a["row_count"] == 3 and res_a["col_count"] == 3

    ExcelService.tabular_to_xlsx(
        json.dumps([{"region": "华南", "owner": "赵六", "amount": 1500}]),
        xlsx_b,
        sheet_name="Q2销售",
    )

    info = ExcelService.inspect_workbook(xlsx_a)
    assert info["sheet_names"] == ["Q1销售"]

    sheet_data = ExcelService.read_sheet(xlsx_a)
    assert sheet_data["headers"] == ["region", "owner", "amount"]
    assert sheet_data["total_rows"] == 3

    for fmt, expected in (("csv", "华东,张三,1200"), ("json", '"张三"'), ("md", "| 华东 |"), ("sql", "INSERT INTO")):
        assert expected in ExcelService.export_sheet(xlsx_a, fmt=fmt)

    merged_rows_p = tmp_path / "merged_all.xlsx"
    m1 = ExcelService.merge_files_to_xlsx([xlsx_a, xlsx_b], merged_rows_p, mode="append_rows")
    assert m1["total_rows"] == 4

    merged_sheets_p = tmp_path / "merged_sheets.xlsx"
    m2 = ExcelService.merge_files_to_xlsx([xlsx_a, xlsx_b], merged_sheets_p, mode="separate_sheets")
    assert m2["sheet_count"] == 2

    split_dir = tmp_path / "split_out"
    sp = ExcelService.split_xlsx_by_column(xlsx_a, "region", split_dir)
    assert sp["group_count"] == 2 and len(sp["files"]) == 2


def test_views_and_mcp_actions_live_integration(tmp_path: Path) -> None:
    async def _run():
        loop = asyncio.get_running_loop()
        page = _FakeAsyncPage(loop)
        cfg = _temp_cfg(tmp_path)

        # SQLite fixture + live DatabaseManagerView
        db_p = tmp_path / "ui.db"
        with sqlite3.connect(db_p) as c:
            c.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT)")
            c.execute("INSERT INTO items VALUES (1, 'Keyboard'), (2, 'Monitor')")

        assert SqliteViewerView is DatabaseManagerView
        db_view = DatabaseManagerView(page, cfg)
        db_view.add_files([db_p])
        await page.drain()
        assert db_view._selected_table == "items"
        assert len(db_view._last_rows) == 2
        db_view._on_tab_change("schema")
        assert "CREATE TABLE items" in db_view._last_ddl
        db_view.cleanup()

        # Excel fixture + live ExcelToolView
        xl_p = tmp_path / "ui.xlsx"
        ExcelService.tabular_to_xlsx("k,v\na,1\nb,2", xl_p)
        xl_view = ExcelToolView(page, cfg)
        xl_view.add_files([xl_p])
        await page.drain()
        assert xl_view._preview_headers == ["k", "v"]
        xl_view.cleanup()

        # LanTransferView + RedisManagerView instantiation & lifecycle
        lan_view = LanTransferView(page, cfg)
        lan_view._on_start()
        assert lan_view.service.is_running is True
        lan_view._on_stop()
        assert lan_view.service.is_running is False
        lan_view.cleanup()

        rd_view = RedisManagerView(page, cfg)
        rd_view._on_tab_change("cli")
        rd_view.cleanup()

        # MCP end-to-end
        from mcp_server.handlers import call_handler
        from mcp_server.runtime import init_runtime

        init_runtime(cfg)
        r1 = json.loads(call_handler("mtools_dev", action="sqlite_viewer", input_path=str(db_p), sqlite_op="schema", table_name="items"))
        assert r1["ok"] is True and "CREATE TABLE items" in r1["ddl"]

        r2 = json.loads(call_handler("mtools_others", action="excel_tool", input_path=str(xl_p), excel_op="read_sheet"))
        assert r2["ok"] is True and r2["total_rows"] == 2

        r3 = json.loads(call_handler("mtools_others", action="lan_transfer", transfer_op="status"))
        assert r3["ok"] is True and "running" in r3

    asyncio.run(_run())


def test_interactive_consoles_redis_sql_ssh_and_math_repl(tmp_path: Path) -> None:
    # 1. Redis interactive REPL: multi-line batch, SELECT <db> stateful switch, and CLI formatting
    srv = _MiniRedisServer()
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        conn = {"host": "127.0.0.1", "port": port, "db": 0, "ssl": False}
        info = RedisManagerService.get_server_info(conn)
        assert info["db_key_counts"].get(0) == 5
        assert info["db_count"] >= 16

        batch = RedisManagerService.execute_session_commands(
            conn,
            "PING\nDBSIZE\nSELECT 3\nLRANGE queue:tasks 0 10\nFLUSHALL",
            current_db=0,
            read_only=True,
        )
        assert batch["switched_db"] == 3
        assert batch["current_db"] == 3
        assert len(batch["entries"]) == 5
        assert batch["entries"][0]["formatted"] == "PONG"
        assert batch["entries"][1]["formatted"] == "(integer) 5"
        assert batch["entries"][2]["formatted"] == "OK" and batch["entries"][2]["db"] == 0
        assert "1) \"job_1\"" in batch["entries"][3]["formatted"] and batch["entries"][3]["db"] == 3
        assert batch["entries"][4]["ok"] is False and "READONLY" in batch["entries"][4]["formatted"]
    finally:
        srv.shutdown()
        srv.server_close()

    # 2. Database multi-statement SQL execution + semicolon-in-string safety
    db_file = tmp_path / "multi_sql.db"
    with sqlite3.connect(db_file) as c:
        c.execute("CREATE TABLE departments (id INT PRIMARY KEY, name TEXT)")
        c.execute("CREATE TABLE employees (id INT PRIMARY KEY, name TEXT)")
        c.execute("INSERT INTO employees VALUES (1, 'Alice'), (2, 'Bob')")
        c.commit()
    sq_conn = {"engine": "sqlite", "file_path": str(db_file)}
    multi_ro = DatabaseManagerService.execute_sql(
        sq_conn,
        "SELECT 1;\nSELECT name FROM employees WHERE name != 'a;DROP TABLE employees' ORDER BY id LIMIT 1;",
        read_only=True,
    )
    assert multi_ro["is_query"] is True
    assert multi_ro["statement_count"] == 2
    assert multi_ro["rows"] == [["Alice"]]

    multi_wr = DatabaseManagerService.execute_sql(
        sq_conn,
        "INSERT INTO departments VALUES (10, 'Infra'); INSERT INTO departments VALUES (11, 'Sec');",
        read_only=False,
    )
    assert multi_wr["is_query"] is False
    assert multi_wr["statement_count"] == 2
    assert multi_wr["affected_rows"] == 2

    # 3. SSH persistent cwd marker parsing
    from services.remote_manager_service import RemoteManagerService

    rm_svc = RemoteManagerService(_temp_cfg(tmp_path))
    host_cfg = {"id": "h1", "name": "Dev", "protocol": "ssh", "host": "10.0.0.8", "port": 22, "username": "ubuntu"}
    fake_proc = MagicMock()
    fake_proc.returncode = 0
    fake_proc.stdout = "nginx.conf\nconf.d\n__MTOOLS_PWD_MARK__:/etc/nginx\n"
    fake_proc.stderr = ""
    with patch("subprocess.run", return_value=fake_proc) as m_run:
        ssh_res = rm_svc.run_ssh_command(host_cfg, "cd /etc/nginx && ls", cwd="/var/www")
        sent_remote = m_run.call_args[0][0][-1]
        assert "cd /var/www" in sent_remote
        assert ssh_res["ok"] is True
        assert ssh_res["cwd"] == "/etc/nginx"
        assert ssh_res["stdout"] == "nginx.conf\nconf.d"

    # 4. Interactive math calculator REPL with variable assignment & ans chaining
    from services.others_pro_service import OthersProService

    math_env: dict = {}
    r_assign = OthersProService.eval_math_expression("price = 200 * 0.85", variables=math_env)
    assert r_assign["result"] == 170 and r_assign["assigned"] == "price"
    assert math_env["price"] == 170 and math_env["ans"] == 170

    r_chain = OthersProService.eval_math_expression("ans * 3 + price", variables=math_env)
    assert r_chain["result"] == 680 and math_env["ans"] == 680

    with pytest.raises(ValueError):
        OthersProService.eval_math_expression("pi = 3", variables=math_env)

