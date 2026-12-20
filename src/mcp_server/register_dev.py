# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from mcp_server import dev_ops, image_ops
from mcp_server.helpers import fail, ok, resolve_input, resolve_output
from mcp_server.handlers import register_handler
from mcp_server.runtime import get_encoding_service, get_output_dir

_MCP_STATIC_SERVER = None
_MCP_WEBHOOK_SERVER = None
_MCP_REVERSE_PROXY = None
_MCP_OPENAPI_MOCK = None


def register_handlers_only() -> None:
    register_handler("mtools_dev", _mtools_dev_impl())


def register(mcp) -> None:
    fn = _mtools_dev_impl()
    register_handler("mtools_dev", fn)
    mcp.tool()(fn)


def _mtools_dev_impl():
    def mtools_dev(
        action: Literal[
            "base64_to_image", "encoding_detect", "encoding_convert", "json_format", "json_minify",
            "http_request", "encoder_decoder", "regex_test", "timestamp_convert",
            "jwt_parse", "uuid_generate", "color_convert", "dns_lookup", "port_scan",
            "format_convert", "text_diff", "crypto", "sql_format", "cron_parse",
            "ssl_cert", "subnet_calc", "json_to_code", "curl_convert",
            "json_query_diff", "csv_tool", "url_parser", "radix_calc", "keygen",
            "text_process", "env_tool", "mock_data", "chmod_cheatsheet", "port_process",
            "sqlite_viewer", "local_server", "webhook_inspector", "http_bench", "totp_tool",
            "docker_convert", "config_gen", "id_inspector", "unicode_inspector", "log_analyzer", "web_css_tool",
            "llm_token", "reverse_proxy", "openapi_mock", "http_probe", "hex_inspector", "git_changelog", "mermaid_table",
            "remote_manager", "cloud_dns", "redis_manager",
            "mcp_inspector", "docker_panel", "har_analyzer", "mqtt_client",
            "mtr_tool", "github_accel", "ftp_server", "git_workbench", "infra_config_tool",
        ],
        text: str = "",
        input_path: str = "",
        output_path: str = "",
        target_encoding: str = "utf-8",
        pattern: str = "",
        timestamp: float = 0,
        timestamp_unit: Literal["s", "ms"] = "s",
        hash_algo: Literal["md5", "sha1", "sha256"] = "sha256",
        method: str = "GET",
        url: str = "",
        headers_json: str = "{}",
        body: str = "",
        body_type: str = "raw",
        source_format: str = "json",
        target_format: str = "yaml",
        color_source: str = "hex",
        color_target: str = "rgb",
        dns_type: str = "A",
        dns_server: str = "8.8.8.8",
        ports: str = "80,443,8080",
        host: str = "",
        cron_expr: str = "",
        cron_count: int = 5,
        crypto_algorithm: str = "SHA256",
        crypto_encrypt: bool = True,
        crypto_mode: str = "CBC",
        crypto_key: str = "",
        crypto_iv: str = "",
        encode_type: str = "base64",
        decode_mode: bool = False,
        left_text: str = "",
        right_text: str = "",
        port: int = 443,
        cidr: str = "",
        new_prefix: int = 0,
        ip: str = "",
        code_target: str = "typescript",
        root_name: str = "Root",
        json_op: Literal["query", "diff", "flatten", "unflatten", "schema"] = "query",
        json_path: str = "$",
        separator: str = ".",
        delimiter: str = ",",
        table_name: str = "my_table",
        dedup: bool = False,
        sort_col: str = "",
        url_op: Literal["parse", "build"] = "parse",
        params_json: str = "{}",
        radix_op: Literal["radix", "bitwise", "ieee754", "bytes"] = "radix",
        source_base: int = 10,
        operand_b: str = "0",
        bitwise_op: Literal["and", "or", "xor", "not", "shl", "shr"] = "xor",
        byte_unit: str = "MB",
        keygen_op: Literal["generate", "inspect", "hmac", "self_signed"] = "generate",
        key_algorithm: str = "ed25519",
        secret: str = "",
        san_list: str = "",
        days: int = 365,
        text_op: str = "stats",
        case_style: str = "camel",
        prefix: str = "",
        suffix: str = "",
        env_op: Literal["convert", "diff", "mask", "template"] = "convert",
        mock_template: str = "users",
        schema_json: str = "",
        count: int = 10,
        seed: int = 0,
        chmod_op: Literal["octal", "cheatsheet"] = "octal",
        octal: str = "755",
        cheatsheet_category: Literal["http", "mime", "regex"] = "http",
        query: str = "",
        port_filter: str = "",
        listen_only: bool = True,
        protocol: Literal["all", "tcp", "udp"] = "all",
        sqlite_op: Literal["inspect", "query", "export", "tables", "schema"] = "inspect",
        limit: int = 200,
        server_op: Literal["start", "status", "stop"] = "status",
        webhook_op: Literal["start", "records", "clear", "stop"] = "records",
        mock_status: int = 200,
        total_requests: int = 20,
        concurrency: int = 5,
        totp_op: Literal["generate", "parse_uri", "build_uri", "random_secret"] = "generate",
        digits: int = 6,
        period: int = 30,
        docker_op: Literal["run_to_compose", "compose_to_run"] = "run_to_compose",
        config_op: Literal["nginx", "gitignore", "editorconfig", "license"] = "nginx",
        domain: str = "example.com",
        upstream: str = "http://127.0.0.1:8000",
        enable_ssl: bool = False,
        enable_ws: bool = False,
        stacks: str = "python,node,macos,windows,ide",
        author: str = "MTools Developer",
        id_op: Literal["generate", "inspect"] = "generate",
        id_kind: str = "uuid7",
        unicode_op: Literal["inspect", "clean"] = "inspect",
        normalize_width: bool = False,
        use_regex: bool = False,
        level_filter: str = "ALL",
        web_op: str = "minify_css",
        color: str = "#667EEA",
        llm_op: Literal["tokens", "chunk", "prompt_render", "prompt_diff"] = "tokens",
        max_tokens: int = 300,
        overlap_tokens: int = 40,
        chunk_strategy: Literal["paragraph", "sentence", "fixed"] = "paragraph",
        proxy_op: Literal["start", "records", "clear", "stop", "replay"] = "records",
        openapi_op: Literal["parse", "codegen", "start_mock", "status", "stop_mock"] = "parse",
        probe_op: Literal["timing", "security", "batch_check"] = "timing",
        hex_op: Literal["magic", "dump", "search", "decode"] = "magic",
        hex_offset: int = 0,
        git_op: Literal["repo", "patch"] = "repo",
        mermaid_op: Literal["sql_er", "json_class", "table", "html_md"] = "sql_er",
        remote_op: Literal["list_hosts", "probe", "parse_ssh_config", "export_rdp", "list_tunnels", "inspect_rdp"] = "list_hosts",
        dns_op: Literal["list_accounts", "list_zones", "list_records", "upsert_record", "delete_record", "verify_propagation", "public_ip", "parse_zone", "export_zone"] = "verify_propagation",
        account_id: str = "",
        zone_id: str = "",
        record_id: str = "",
        rr: str = "@",
        record_value: str = "",
        ttl: int = 600,
        proxied: bool = False,
        username: str = "",
        db_engine: Literal["sqlite", "mysql", "postgres"] = "sqlite",
        db_password: str = "",
        database: str = "",
        redis_op: Literal["info", "scan", "get", "command"] = "info",
        redis_db: int = 0,
        mcp_op: Literal["inspect", "call_tool", "read_resource"] = "inspect",
        transport: Literal["streamable_http", "stdio", "sse"] = "streamable_http",
        command_line: str = "",
        tool_name: str = "",
        docker_panel_op: Literal["status", "containers", "images", "inspect", "logs", "start", "stop", "restart"] = "status",
        har_op: Literal["analyze", "sanitize", "to_curl"] = "analyze",
        mqtt_op: Literal["publish", "list_profiles"] = "publish",
        topic: str = "",
        qos: int = 0,
        retain: bool = False,
        mtr_op: Literal["icmp", "tcp"] = "icmp",
        mtr_rounds: int = 3,
        max_hops: int = 20,
        gh_op: Literal["convert_url", "scan_domains", "find_best_ip", "git_status", "ssh_443"] = "convert_url",
        mirror_prefix: str = "https://ghfast.top/",
    ) -> str:
        """开发工具：编码/JSON/HTTP/JWT/加密/DNS/端口扫描/格式转换等（WebSocket 请用 mtools_websocket）。"""
        try:
            if action == "base64_to_image":
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "decoded.png"
                image_ops.base64_to_image(text, out)
                return ok({"output_path": str(out)})
            if action == "encoding_detect":
                enc = get_encoding_service()
                return ok(enc.detect_encoding(resolve_input(input_path)))
            if action == "encoding_convert":
                src = resolve_input(input_path)
                out = resolve_output(src, output_path or None)
                enc = get_encoding_service()
                success, message = enc.convert_encoding(src, out, target_encoding)
                return ok({"output_path": str(out), "message": message}) if success else fail(message)
            if action == "json_format":
                return ok({"formatted": json.dumps(json.loads(text), ensure_ascii=False, indent=2)})
            if action == "json_minify":
                return ok({"minified": json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))})
            if action == "http_request":
                from services.http_service import HttpService
                headers = json.loads(headers_json) if headers_json else {}
                ok2, result = HttpService().send_request(method, url, headers=headers, body=body or None, body_type=body_type)
                return ok(result) if ok2 else fail(str(result))
            if action == "encoder_decoder":
                return ok({"result": dev_ops.encoder_decoder(text, encode_type, decode_mode)})
            if action == "regex_test":
                import re
                matches = re.findall(pattern, text)
                return ok({"matches": matches, "count": len(matches)})
            if action == "timestamp_convert":
                if timestamp <= 0:
                    return fail("需要 timestamp")
                ts = timestamp / 1000 if timestamp_unit == "ms" else timestamp
                dt = datetime.fromtimestamp(ts, tz=timezone.utc)
                return ok({"iso": dt.isoformat(), "local": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"), "timestamp_s": ts})
            if action == "jwt_parse":
                return ok(dev_ops.parse_jwt(text))
            if action == "uuid_generate":
                return ok({"uuid": str(uuid.uuid4())})
            if action == "color_convert":
                return ok({"result": dev_ops.color_convert(text, color_source, color_target)})
            if action == "dns_lookup":
                return ok({"records": dev_ops.dns_lookup(host or text, dns_type, dns_server)})
            if action == "port_scan":
                import asyncio
                port_list = [int(p.strip()) for p in ports.split(",") if p.strip()]
                results = asyncio.run(dev_ops.port_scan(host or text, port_list))
                return ok({"results": results})
            if action == "format_convert":
                return ok({"converted": dev_ops.format_convert_data(text, source_format, target_format)})
            if action == "text_diff":
                return ok({"diff": dev_ops.text_diff(left_text or text, right_text)})
            if action == "crypto":
                result = dev_ops.crypto_process(crypto_algorithm, text, encrypt=crypto_encrypt, mode=crypto_mode, key=crypto_key, iv=crypto_iv)
                return ok({"result": result})
            if action == "sql_format":
                import sqlparse
                return ok({"formatted": sqlparse.format(text, reindent=True, keyword_case="upper")})
            if action == "cron_parse":
                return ok({"next_runs": dev_ops.cron_next_runs(cron_expr or text, cron_count)})
            if action == "ssl_cert":
                from services.dev_extra_service import DevExtraService
                svc = DevExtraService()
                if input_path:
                    pem = resolve_input(input_path).read_text(encoding="utf-8", errors="replace")
                    return ok(svc.parse_pem_certificate(pem))
                if text.strip() and "BEGIN CERTIFICATE" in text:
                    return ok(svc.parse_pem_certificate(text))
                res = svc.inspect_remote_certificate(host or text, port=port)
                res.pop("pem", None)
                return ok(res)
            if action == "subnet_calc":
                from services.dev_extra_service import DevExtraService
                svc = DevExtraService()
                target_cidr = cidr or text
                if ip.strip():
                    return ok(svc.check_ip_in_subnet(ip, target_cidr))
                if new_prefix > 0:
                    return ok({"subnets": svc.split_subnet(target_cidr, new_prefix)})
                return ok(svc.calculate_subnet(target_cidr))
            if action == "json_to_code":
                from services.dev_extra_service import DevExtraService
                raw = resolve_input(input_path).read_text(encoding="utf-8") if (input_path and not text.strip()) else text
                return ok({"code": DevExtraService().json_to_code(raw, target=code_target, root_name=root_name)})
            if action == "curl_convert":
                from services.dev_extra_service import DevExtraService
                return ok({"code": DevExtraService().curl_to_code(text, target=code_target)})
            if action == "json_query_diff":
                from services.dev_data_service import DevDataService
                svc = DevDataService()
                if json_op == "query":
                    return ok({"matches": svc.json_path_query(text, json_path)})
                if json_op == "diff":
                    return ok(svc.json_semantic_diff(text, right_text or "{}"))
                if json_op == "flatten":
                    return ok({"flattened": svc.json_flatten(text, separator=separator or ".")})
                if json_op == "unflatten":
                    return ok({"unflattened": svc.json_unflatten(text, separator=separator or ".")})
                if json_op == "schema":
                    return ok({"schema": svc.json_to_schema(text, title=root_name or "Root")})
                return fail(f"未知 json_op: {json_op}")
            if action == "csv_tool":
                from services.dev_data_service import DevDataService
                res = DevDataService.csv_convert(
                    text,
                    source_format=source_format or "csv",
                    target_format=target_format or "json",
                    delimiter=delimiter or ",",
                    table_name=table_name or "my_table",
                    dedup=bool(dedup),
                    sort_col=sort_col or "",
                )
                return ok({"result": res})
            if action == "url_parser":
                from services.dev_data_service import DevDataService
                if url_op == "build":
                    params = json.loads(params_json) if params_json.strip() else {}
                    built = DevDataService.build_url(
                        scheme="https",
                        host=host or "example.com",
                        port=str(port) if port and port != 443 else "",
                        path=text or "",
                        params=params,
                    )
                    return ok({"url": built})
                return ok(DevDataService.parse_url(url or text))
            if action == "radix_calc":
                from services.dev_sys_service import DevSysService
                if radix_op == "radix":
                    return ok(DevSysService.convert_radix(text, source_base=int(source_base)))
                if radix_op == "bitwise":
                    return ok(DevSysService.bitwise_op(text, operand_b, bitwise_op, base=int(source_base)))
                if radix_op == "ieee754":
                    return ok(DevSysService.float_to_ieee754(float(text)))
                if radix_op == "bytes":
                    return ok(DevSysService.convert_byte_size(float(text), unit=byte_unit or "MB"))
                return fail(f"未知 radix_op: {radix_op}")
            if action == "keygen":
                from services.dev_sys_service import DevSysService
                if keygen_op == "generate":
                    return ok(DevSysService.generate_keypair(algorithm=key_algorithm or "ed25519", passphrase=secret or ""))
                if keygen_op == "inspect":
                    return ok(DevSysService.inspect_key(text))
                if keygen_op == "hmac":
                    algo = key_algorithm if key_algorithm in ("sha256", "sha512", "sha1", "md5") else "sha256"
                    return ok(DevSysService.compute_hmac(text, secret=secret, algorithm=algo))
                if keygen_op == "self_signed":
                    sans = [s.strip() for s in san_list.split(",") if s.strip()] if san_list.strip() else None
                    return ok(DevSysService.generate_self_signed_cert(common_name=host or "localhost", san_list=sans, days=int(days)))
                return fail(f"未知 keygen_op: {keygen_op}")
            if action == "text_process":
                from services.dev_data_service import DevDataService
                op_clean = (text_op or "stats").strip().lower()
                if op_clean == "stats":
                    return ok(DevDataService.text_stats(text))
                if op_clean == "case":
                    return ok({"result": DevDataService.convert_case(text, case_style or "camel")})
                ops = [p.strip() for p in op_clean.split(",") if p.strip()]
                return ok({"result": DevDataService.process_text(text, ops, prefix=prefix, suffix=suffix, separator=separator or ", ")})
            if action == "env_tool":
                from services.dev_data_service import DevDataService
                if env_op == "convert":
                    return ok({"result": DevDataService.env_convert(text, source_format=source_format or "env", target_format=target_format or "json")})
                if env_op == "diff":
                    return ok(DevDataService.env_diff(text, right_text or ""))
                if env_op in ("mask", "template"):
                    return ok({"result": DevDataService.env_redact(text, mode=env_op)})
                return fail(f"未知 env_op: {env_op}")
            if action == "mock_data":
                from services.dev_data_service import DevDataService
                schema = json.loads(schema_json) if schema_json.strip() else DevDataService.MOCK_TEMPLATES.get(mock_template, DevDataService.MOCK_TEMPLATES["users"])
                fmt = target_format if target_format in ("json", "csv", "sql") else "json"
                out_str = DevDataService.generate_mock_data(
                    schema=schema,
                    count=int(count),
                    output_format=fmt,
                    table_name=table_name or "mock_data",
                    seed=int(seed) if seed else None,
                )
                return ok({"result": out_str, "format": fmt})
            if action == "chmod_cheatsheet":
                from services.dev_sys_service import DevSysService
                if chmod_op == "cheatsheet":
                    return ok({"items": DevSysService.search_cheatsheet(cheatsheet_category or "http", query=query)})
                return ok(DevSysService.chmod_from_octal(octal or "755"))
            if action == "port_process":
                from services.dev_sys_service import DevSysService
                ports_list = DevSysService.list_listening_ports(
                    filter_text=port_filter,
                    listen_only=bool(listen_only),
                    protocol=protocol or "all",
                )
                return ok({
                    "system": DevSysService.get_system_snapshot(),
                    "ports": ports_list,
                    "count": len(ports_list),
                })
            if action == "sqlite_viewer":
                if db_engine in ("mysql", "postgres") and host.strip():
                    from services.database_manager_service import DatabaseManagerService
                    conn_cfg = {
                        "engine": db_engine,
                        "host": host.strip(),
                        "port": int(port if port != 443 else (3306 if db_engine == "mysql" else 5432)),
                        "user": username.strip(),
                        "password": db_password,
                        "database": database.strip(),
                    }
                    if sqlite_op == "query":
                        return ok(DatabaseManagerService.execute_sql(conn_cfg, text, database=database or None, read_only=True, max_rows=int(limit)))
                    if sqlite_op == "schema":
                        return ok(DatabaseManagerService.inspect_table(conn_cfg, table_name, database=database or None))
                    if sqlite_op == "export":
                        res = DatabaseManagerService.browse_table(conn_cfg, table_name, database=database or None, limit=int(limit))
                        return ok({"exported": DatabaseManagerService.export_rows(res["columns"], res["rows"], fmt=target_format or "json", table_name=table_name)})
                    return ok({"tables": DatabaseManagerService.list_tables(conn_cfg, database or None)})
                from services.dev_pro_service import DevProService
                db = resolve_input(input_path)
                if sqlite_op == "query":
                    return ok(DevProService.sqlite_query(db, text, limit=int(limit), read_only=True))
                if sqlite_op == "schema":
                    from services.database_manager_service import DatabaseManagerService
                    return ok(DatabaseManagerService.inspect_table({"engine": "sqlite", "file_path": str(db)}, table_name))
                if sqlite_op == "export":
                    return ok({"exported": DevProService.sqlite_export_table(db, table_name or "users", fmt=target_format or "json", limit=int(limit))})
                return ok(DevProService.sqlite_inspect(db))
            if action == "local_server":
                global _MCP_STATIC_SERVER
                from services.dev_pro_service import LocalStaticServer
                if _MCP_STATIC_SERVER is None:
                    _MCP_STATIC_SERVER = LocalStaticServer()
                if server_op == "start":
                    if not input_path.strip():
                        return fail("start 需要 input_path（目录路径）")
                    use_port = 0 if port == 443 else int(port)
                    return ok(_MCP_STATIC_SERVER.start(Path(input_path), port=use_port))
                if server_op == "stop":
                    _MCP_STATIC_SERVER.stop()
                    return ok({"running": False})
                return ok({"running": _MCP_STATIC_SERVER.is_running, "port": _MCP_STATIC_SERVER.port, "root_dir": str(_MCP_STATIC_SERVER.root_dir or "")})
            if action == "webhook_inspector":
                global _MCP_WEBHOOK_SERVER
                from services.dev_pro_service import WebhookCaptureServer
                if _MCP_WEBHOOK_SERVER is None:
                    _MCP_WEBHOOK_SERVER = WebhookCaptureServer()
                if webhook_op == "start":
                    if body:
                        _MCP_WEBHOOK_SERVER.set_mock_response(status_code=int(mock_status), body=body)
                    use_port = 0 if port == 443 else int(port)
                    return ok(_MCP_WEBHOOK_SERVER.start(port=use_port))
                if webhook_op == "clear":
                    _MCP_WEBHOOK_SERVER.clear_records()
                    return ok({"cleared": True})
                if webhook_op == "stop":
                    _MCP_WEBHOOK_SERVER.stop()
                    return ok({"running": False})
                return ok({"running": _MCP_WEBHOOK_SERVER.is_running, "port": _MCP_WEBHOOK_SERVER.port, "records": _MCP_WEBHOOK_SERVER.get_records()})
            if action == "http_bench":
                from services.dev_pro_service import DevProService
                hdrs = json.loads(headers_json) if headers_json.strip() else {}
                return ok(DevProService.http_benchmark(
                    url=url or text, method=method, headers=hdrs, body=body or None,
                    total_requests=int(total_requests), concurrency=int(concurrency),
                ))
            if action == "totp_tool":
                from services.dev_pro_service import DevProService
                if totp_op == "random_secret":
                    return ok({"secret": DevProService.generate_totp_secret()})
                if totp_op == "parse_uri":
                    return ok(DevProService.parse_otpauth_uri(text or secret))
                if totp_op == "build_uri":
                    return ok({"uri": DevProService.build_otpauth_uri(secret or text, digits=int(digits), period=int(period), algorithm=hash_algo)})
                return ok(DevProService.totp_generate(secret or text, digits=int(digits), period=int(period), algorithm=hash_algo))
            if action == "docker_convert":
                from services.dev_ops_service import DevOpsService
                if docker_op == "compose_to_run":
                    return ok({"result": DevOpsService.compose_to_docker_run(text)})
                return ok({"result": DevOpsService.docker_run_to_compose(text)})
            if action == "config_gen":
                from services.dev_ops_service import DevOpsService
                if config_op == "gitignore":
                    return ok({"result": DevOpsService.generate_gitignore([s.strip() for s in stacks.split(",") if s.strip()])})
                if config_op == "editorconfig":
                    return ok({"result": DevOpsService.generate_editorconfig()})
                if config_op == "license":
                    return ok({"result": DevOpsService.generate_license(author=author)})
                return ok({"result": DevOpsService.generate_nginx_config(domain=domain, upstream=upstream, enable_ssl=enable_ssl, enable_ws=enable_ws)})
            if action == "id_inspector":
                from services.dev_ops_service import DevOpsService
                if id_op == "inspect":
                    return ok(DevOpsService.inspect_id(text))
                return ok({"ids": DevOpsService.generate_ids(kind=id_kind, count=int(count))})
            if action == "unicode_inspector":
                from services.dev_ops_service import DevOpsService
                if unicode_op == "clean":
                    return ok(DevOpsService.clean_invisible_chars(text, normalize_width=normalize_width))
                return ok(DevOpsService.inspect_unicode(text))
            if action == "log_analyzer":
                from services.dev_ops_service import DevOpsService
                raw_log = resolve_input(input_path).read_text(encoding="utf-8", errors="replace") if (input_path and not text.strip()) else text
                return ok(DevOpsService.analyze_logs(raw_log, keyword=query, use_regex=use_regex, level_filter=level_filter))
            if action == "web_css_tool":
                from services.dev_ops_service import DevOpsService
                wop = (web_op or "minify_css").strip().lower()
                if wop == "format_css":
                    return ok({"result": DevOpsService.format_css(text)})
                if wop == "minify_html":
                    return ok({"result": DevOpsService.minify_html(text)})
                if wop == "strip_html":
                    return ok({"result": DevOpsService.strip_html_tags(text)})
                if wop == "minify_js":
                    return ok({"result": DevOpsService.minify_js(text)})
                if wop in ("css_glass", "css_gradient", "css_shadow"):
                    eff = {"css_glass": "glassmorphism", "css_gradient": "gradient", "css_shadow": "box_shadow"}[wop]
                    return ok({"result": DevOpsService.generate_css_effect(eff, color1=color or "#667EEA")})
                return ok({"result": DevOpsService.minify_css(text)})
            if action == "llm_token":
                from services.dev_advanced_service import DevAdvancedService
                if llm_op == "chunk":
                    return ok(DevAdvancedService.chunk_text_rag(
                        text, max_tokens=int(max_tokens), overlap_tokens=int(overlap_tokens), strategy=chunk_strategy,
                    ))
                if llm_op == "prompt_render":
                    vars_dict = json.loads(params_json) if params_json.strip() else {}
                    return ok(DevAdvancedService.render_prompt_template(text, vars_dict))
                if llm_op == "prompt_diff":
                    return ok({"diff": DevAdvancedService.diff_prompts(text, right_text)})
                return ok(DevAdvancedService.estimate_tokens(text))
            if action == "reverse_proxy":
                global _MCP_REVERSE_PROXY
                from services.dev_advanced_service import LocalReverseProxyServer
                if _MCP_REVERSE_PROXY is None:
                    _MCP_REVERSE_PROXY = LocalReverseProxyServer()
                if proxy_op == "start":
                    use_port = 0 if port == 443 else int(port)
                    return ok(_MCP_REVERSE_PROXY.start(target_base=url or text, port=use_port))
                if proxy_op == "clear":
                    _MCP_REVERSE_PROXY.clear_records()
                    return ok({"cleared": True})
                if proxy_op == "stop":
                    _MCP_REVERSE_PROXY.stop()
                    return ok({"running": False})
                if proxy_op == "replay":
                    recs = _MCP_REVERSE_PROXY.get_records()
                    if not recs:
                        return fail("暂无抓包记录可重放")
                    target_rec = recs[0]
                    if text.strip():
                        for r in recs:
                            if str(r.get("id")) == text.strip():
                                target_rec = r
                                break
                    return ok(LocalReverseProxyServer.replay_record(target_rec))
                return ok({"running": _MCP_REVERSE_PROXY.is_running, "port": _MCP_REVERSE_PROXY.port, "records": _MCP_REVERSE_PROXY.get_records()})
            if action == "openapi_mock":
                global _MCP_OPENAPI_MOCK
                from services.dev_advanced_service import DevAdvancedService, OpenApiMockServer
                if _MCP_OPENAPI_MOCK is None:
                    _MCP_OPENAPI_MOCK = OpenApiMockServer()
                if openapi_op == "stop_mock":
                    _MCP_OPENAPI_MOCK.stop()
                    return ok({"running": False})
                if openapi_op == "status":
                    return ok({"running": _MCP_OPENAPI_MOCK.is_running, "port": _MCP_OPENAPI_MOCK.port, "route_count": len(_MCP_OPENAPI_MOCK._routes)})
                raw_spec = resolve_input(input_path).read_text(encoding="utf-8", errors="replace") if (input_path and not text.strip()) else text
                if openapi_op == "codegen":
                    lang = "python" if (code_target or "").lower().startswith("py") else "typescript"
                    return ok({"code": DevAdvancedService.generate_openapi_client(raw_spec, language=lang), "language": lang})
                if openapi_op == "start_mock":
                    use_port = 0 if port == 443 else int(port)
                    return ok(_MCP_OPENAPI_MOCK.start(raw_spec, port=use_port))
                return ok(DevAdvancedService.parse_openapi_spec(raw_spec))
            if action == "http_probe":
                import asyncio
                import re
                from services.dev_advanced_service import DevAdvancedService
                if probe_op == "security":
                    return ok(DevAdvancedService.audit_security_headers(url or text))
                if probe_op == "batch_check":
                    urls = [u.strip() for u in re.split(r"[\n,]+", text or url) if u.strip()]
                    return ok({"results": asyncio.run(DevAdvancedService.batch_check_urls_async(urls))})
                return ok(DevAdvancedService.probe_http_timing(url or text))
            if action == "hex_inspector":
                from services.dev_binary_git_service import DevBinaryGitService
                if input_path:
                    src = resolve_input(input_path)
                    raw_bytes = src.read_bytes()
                    fname = src.name
                else:
                    raw_bytes = text.encode("utf-8")
                    fname = ""
                if hex_op == "dump":
                    return ok({"dump": DevBinaryGitService.hex_dump(raw_bytes, offset=int(hex_offset), length=int(limit or 2048))})
                if hex_op == "search":
                    mode = "ascii" if encode_type == "ascii" else "hex"
                    hits = DevBinaryGitService.search_hex_pattern(raw_bytes, query or text, mode=mode)
                    return ok({"offsets": hits, "count": len(hits)})
                if hex_op == "decode":
                    return ok(DevBinaryGitService.decode_at_offset(raw_bytes, offset=int(hex_offset)))
                return ok(DevBinaryGitService.detect_magic_bytes(raw_bytes, filename=fname))
            if action == "git_changelog":
                from services.dev_binary_git_service import DevBinaryGitService
                if git_op == "patch":
                    raw_diff = resolve_input(input_path).read_text(encoding="utf-8", errors="replace") if (input_path and not text.strip()) else text
                    return ok(DevBinaryGitService.parse_patch_summary(raw_diff))
                repo_dir = Path(input_path or ".").expanduser().resolve()
                return ok(DevBinaryGitService.analyze_git_repo(repo_dir, max_commits=int(limit or 300)))
            if action == "mermaid_table":
                from services.dev_binary_git_service import DevBinaryGitService
                if mermaid_op == "json_class":
                    return ok({"result": DevBinaryGitService.json_to_mermaid_class(text, root_name=root_name or "Root")})
                if mermaid_op == "table":
                    fmt = target_format if target_format in ("markdown", "html", "latex", "csv") else "markdown"
                    return ok({"result": DevBinaryGitService.convert_table_text(text, output_format=fmt)})
                if mermaid_op == "html_md":
                    return ok({"result": DevBinaryGitService.html_to_markdown(text)})
                return ok({"result": DevBinaryGitService.ddl_to_mermaid_er(text)})
            if action == "remote_manager":
                from mcp_server.runtime import get_config_service
                from services.remote_manager_service import RemoteManagerService
                try:
                    cfg = get_config_service()
                except RuntimeError:
                    from services.config_service import ConfigService
                    cfg = ConfigService()
                svc = RemoteManagerService(cfg)
                if remote_op == "probe":
                    if not host.strip():
                        return fail("probe 需要提供 host")
                    return ok(svc.probe_host(host.strip(), int(port or 22)))
                if remote_op == "parse_ssh_config":
                    raw = text if text.strip() else (Path.home() / ".ssh" / "config").read_text(encoding="utf-8", errors="replace")
                    return ok({"hosts": svc.parse_ssh_config(raw)})
                if remote_op == "export_rdp":
                    if not host.strip():
                        return fail("export_rdp 需要提供 host")
                    content = svc.generate_rdp_content({
                        "host": host.strip(),
                        "port": int(port or 3389),
                        "username": username.strip(),
                    })
                    return ok({"rdp": content})
                if remote_op == "list_tunnels":
                    return ok({"tunnels": svc.list_tunnels_with_status()})
                if remote_op == "inspect_rdp":
                    if not host.strip():
                        return fail("inspect_rdp 需要提供 host")
                    from services.remote_session_hub import inspect_rdp_endpoint
                    return ok(inspect_rdp_endpoint(host.strip(), int(port if port != 443 else 3389)))
                if remote_op == "probe_ipmi":
                    if not host.strip():
                        return fail("probe_ipmi 需要提供 host")
                    from services.ipmi_bmc_service import probe_ipmi_endpoint
                    return ok(probe_ipmi_endpoint(host.strip(), int(port if port != 443 else 623)))
                if remote_op == "list_serial_ports":
                    from services.serial_port_service import list_serial_ports
                    ports = list_serial_ports()
                    return ok({"ports": ports, "count": len(ports)})
                items = svc.list_hosts(protocol=protocol if protocol in ("ssh", "ftp", "rdp", "vnc", "ipmi", "serial") else "all", query=query)
                safe_items = [{**h, "password": "***" if h.get("password") else ""} for h in items]
                return ok({"hosts": safe_items, "count": len(safe_items)})
            if action == "cloud_dns":
                from mcp_server.runtime import get_config_service
                from services.cloud_dns_service import CloudDnsService
                try:
                    cfg = get_config_service()
                except RuntimeError:
                    from services.config_service import ConfigService
                    cfg = ConfigService()
                svc = CloudDnsService(cfg)
                if dns_op == "list_accounts":
                    accs = svc.list_accounts(mask_secrets=True)
                    return ok({"accounts": accs, "count": len(accs)})
                if dns_op == "list_zones":
                    return ok({"zones": svc.list_zones(account_id)})
                if dns_op == "list_records":
                    return ok({"records": svc.list_records(account_id, zone_id or domain, domain)})
                if dns_op == "upsert_record":
                    res = svc.upsert_record(
                        account_id, zone_id or domain, domain,
                        rr=rr, rtype=dns_type, value=record_value or text,
                        ttl=int(ttl or 600), proxied=bool(proxied), record_id=record_id,
                    )
                    return ok(res)
                if dns_op == "delete_record":
                    svc.delete_record(account_id, zone_id or domain, domain, record_id)
                    return ok({"deleted": True, "record_id": record_id})
                if dns_op == "public_ip":
                    return ok({"ipv4": svc.get_public_ip(4)})
                if dns_op == "parse_zone":
                    return ok({"records": svc.parse_bind_zone(domain, text)})
                if dns_op == "export_zone":
                    recs = svc.list_records(account_id, zone_id or domain, domain)
                    return ok({"zone": svc.export_bind_zone(domain, recs)})
                return ok({"results": svc.verify_propagation(domain or text, dns_type, record_value)})
            if action == "redis_manager":
                from services.redis_manager_service import RedisManagerService
                conn_cfg = {
                    "host": host.strip() or "127.0.0.1",
                    "port": int(port if port != 443 else 6379),
                    "username": username.strip(),
                    "password": db_password,
                    "db": int(redis_db),
                }
                if redis_op == "scan":
                    return ok(RedisManagerService.scan_keys(conn_cfg, pattern=pattern or "*", limit=int(limit)))
                if redis_op == "get":
                    return ok(RedisManagerService.inspect_key(conn_cfg, query or text))
                if redis_op == "command":
                    return ok(RedisManagerService.execute_command(conn_cfg, text, read_only=True))
                return ok(RedisManagerService.get_server_info(conn_cfg))
            if action == "mcp_inspector":
                import json as _json
                from services.mcp_inspector_service import McpInspectorService
                svc = McpInspectorService(config_service=get_config_service())
                mcfg = {
                    "transport": transport,
                    "url": url,
                    "headers_text": headers_json if headers_json != "{}" else "",
                    "command_line": command_line,
                }
                if mcp_op == "call_tool":
                    args_dict = _json.loads(params_json or "{}")
                    return ok(svc.call_tool(mcfg, tool_name or query, arguments=args_dict))
                if mcp_op == "read_resource":
                    import asyncio as _aio
                    return ok(_aio.run(svc.read_resource_async(mcfg, query or url)))
                return ok(svc.inspect_server(mcfg))
            if action == "docker_panel":
                from services.docker_panel_service import DockerPanelService
                dsvc = DockerPanelService()
                if docker_panel_op == "containers":
                    return ok({"containers": dsvc.list_containers(all_containers=True)})
                if docker_panel_op == "images":
                    return ok({"images": dsvc.list_images()})
                if docker_panel_op == "inspect":
                    return ok(dsvc.inspect_container(query or text))
                if docker_panel_op == "logs":
                    return ok({"logs": dsvc.get_container_logs(query or text, tail=int(limit))})
                if docker_panel_op in ("start", "stop", "restart"):
                    return ok(dsvc.container_action(query or text, docker_panel_op))
                return ok(dsvc.probe_status())
            if action == "har_analyzer":
                from services.har_analyzer_service import HarAnalyzerService
                src_har = resolve_input(input_path) if input_path.strip() else text
                if har_op == "sanitize":
                    sanitized = HarAnalyzerService.sanitize_har(src_har)
                    if output_path.strip():
                        out = Path(output_path).expanduser().resolve()
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_text(sanitized, encoding="utf-8")
                        return ok({"output_path": str(out)})
                    return ok({"sanitized_har": sanitized})
                analyzed = HarAnalyzerService.analyze_har(src_har)
                if har_op == "to_curl":
                    idx = int(query or "0")
                    entries = analyzed.get("entries") or []
                    if not (0 <= idx < len(entries)):
                        return fail(f"HAR 请求索引超出范围: {idx}")
                    return ok({"curl": HarAnalyzerService.entry_to_curl(entries[idx])})
                return ok(analyzed)
            if action == "mqtt_client":
                from services.mqtt_client_service import MqttClientService
                msvc = MqttClientService(config_service=get_config_service())
                if mqtt_op == "list_profiles":
                    return ok({"profiles": msvc.list_profiles()})
                p_port = int(port if port != 443 else 1883)
                return ok(
                    msvc.publish_once(
                        host=host.strip() or "127.0.0.1",
                        port=p_port,
                        use_tls=enable_ssl,
                        topic=topic or query,
                        payload=text or body,
                        qos=int(qos),
                        retain=bool(retain),
                        username=username.strip(),
                        password=db_password,
                    )
                )
            if action == "mtr_tool":
                from services.mtr_service import MtrService
                target = host.strip() or url.strip() or text.strip()
                if not target:
                    return fail("mtr_tool 需要提供 host（目标域名/IP/URL）")
                return ok(
                    MtrService.run_quick_report(
                        target,
                        rounds=int(mtr_rounds or 3),
                        mode=mtr_op,
                        port=int(port or 443),
                        max_hops=int(max_hops or 20),
                    )
                )
            if action == "github_accel":
                from services.github_accel_service import GithubAccelService
                if gh_op == "scan_domains":
                    return ok(GithubAccelService.scan_all_github_domains())
                if gh_op == "find_best_ip":
                    return ok(GithubAccelService.find_best_ip_for_domain((domain or host or "github.com").strip()))
                if gh_op == "git_status":
                    return ok(GithubAccelService.get_git_proxy_status())
                if gh_op == "ssh_443":
                    return ok(GithubAccelService.probe_ssh_443())
                raw_link = url.strip() or text.strip()
                if not raw_link:
                    return fail("convert_url 需要提供 url（GitHub 链接或 git@github.com 地址）")
                return ok(GithubAccelService.convert_github_url(raw_link, mirror_prefix=mirror_prefix))
            if action == "ftp_server":
                from services.ftp_tftp_service import FtpClientSession, FtpTftpServerHub

                hub = FtpTftpServerHub.instance()
                sub = (text or "status").strip().lower()
                if sub == "start_ftp":
                    if not input_path:
                        return fail("start_ftp 需要提供 input_path（共享根目录）")
                    return ok(hub.ftp.start(Path(input_path), port=int(port or 2121), allow_anonymous=not bool(username), username=username or "admin", password=db_password))
                if sub == "stop_ftp":
                    hub.ftp.stop()
                    return ok(hub.ftp.get_stats())
                if sub == "start_tftp":
                    if not input_path:
                        return fail("start_tftp 需要提供 input_path（TFTP 根目录）")
                    return ok(hub.tftp.start(Path(input_path), port=int(port or 6969)))
                if sub == "stop_tftp":
                    hub.tftp.stop()
                    return ok(hub.tftp.get_stats())
                if sub == "list_remote" and host:
                    cli = FtpClientSession({"host": host, "port": int(port or 21), "username": username or "anonymous", "password": db_password})
                    try:
                        cli.connect()
                        return ok(cli.list_dir(input_path or "/"))
                    finally:
                        cli.close()
                return ok({"ftp": hub.ftp.get_stats(), "tftp": hub.tftp.get_stats(), "logs": hub.get_combined_logs(limit=30)})
            if action == "git_workbench":
                from services.git_workbench_service import GitWorkbenchService
                gw = GitWorkbenchService()
                repo = gw.discover_repo(input_path or ".")
                if repo is None:
                    return fail("未发现有效 Git 仓库")
                op = (text or "status").strip().lower()
                if op == "log":
                    return ok({"repo": str(repo), "commits": gw.get_log(repo, limit=25)})
                if op == "diff":
                    diff = gw.get_diff(repo)
                    return ok({"repo": str(repo), "diff": diff[:12000], "review": gw.build_review_summary(diff)})
                st = gw.get_status(repo)
                return ok({"repo": str(repo), "status": st, "branches": gw.list_branches(repo)})
            if action == "infra_config_tool":
                from services.infra_config_service import audit_compose_config, audit_nginx_config
                raw = (text or "").strip()
                if not raw and input_path:
                    raw = Path(input_path).read_text(encoding="utf-8", errors="replace")
                if not raw:
                    return fail("请提供 text 或 input_path")
                if "services:" in raw and "server {" not in raw:
                    return ok({"kind": "compose", **audit_compose_config(raw)})
                return ok({"kind": "nginx", **audit_nginx_config(raw)})
            return fail(f"未知 action: {action}")
        except Exception as exc:
            return fail(str(exc))

    return mtools_dev
