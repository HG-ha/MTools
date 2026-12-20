# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from mcp_server import others_ops
from mcp_server.helpers import fail, ok, resolve_input, resolve_output
from mcp_server.media_ops import id_photo_process
from mcp_server.handlers import register_handler
from mcp_server.runtime import get_config_service, get_output_dir, get_translate_service

_MCP_FOLDER_WATCHER = None
_MCP_LAN_TRANSFER = None


def register_handlers_only() -> None:
    register_handler("mtools_others", _mtools_others_impl())


def register_ai_subtitle_only(mcp) -> None:
    mcp.tool()(_mtools_ai_subtitle_fix_impl())


def register(mcp) -> None:
    register_handlers_only()
    mcp.tool()(_mtools_others_impl())
    register_ai_subtitle_only(mcp)


def _mtools_others_impl():
    def mtools_others(
        action: Literal[
            "windows_update", "image_to_url", "file_to_url", "icp_query", "id_photo", "translate",
            "pdf_tool", "docx_tool", "batch_rename", "file_hash", "workflow",
            "project_stats", "svg_tool",
            "archive_tool", "dir_sync", "disk_analyzer", "file_encrypt", "pii_redact", "snippet_vault", "unit_calc",
            "clipboard_history", "folder_watcher", "fulltext_search", "data_chart", "shamir_secret", "hosts_timezone",
            "lan_transfer", "excel_tool",
            "system_monitor", "pptx_epub_tool", "notepad", "reminder",
            "screen_pin", "screen_ruler_picker", "invoice_extractor",
        ],
        input_path: str = "",
        output_path: str = "",
        input_paths: str = "",
        text: str = "",
        target_lang: str = "zh-Hans",
        source_lang: str = "",
        expires_in: Literal["1d", "7d", "30d"] = "7d",
        storage_type: Literal["permanent", "temporary"] = "permanent",
        temp_hours: str = "24h",
        query_type: Literal["web", "app", "mapp", "kapp"] = "web",
        domain: str = "",
        windows_update_cmd: Literal["status", "disable", "restore"] = "status",
        photo_width: int = 413,
        photo_height: int = 295,
        bg_color: str = "#438EDB",
        base_url: str = "",
        api_key: str = "",
        ai_model: str = "",
        fix_language: str = "zh",
        pdf_action: Literal[
            "info", "merge", "split", "delete", "rotate", "encrypt", "decrypt",
            "watermark", "extract_text", "extract_images", "images_to_pdf",
        ] = "info",
        page_ranges: str = "",
        every_n: int = 1,
        angle: int = 90,
        password: str = "",
        docx_action: Literal["info", "to_markdown", "to_html", "to_text", "extract_images", "strip_metadata"] = "to_markdown",
        find_text: str = "",
        replace_text: str = "",
        use_regex: bool = False,
        prefix: str = "",
        suffix: str = "",
        numbering: bool = False,
        dry_run: bool = True,
        hash_action: Literal["checksum", "duplicates"] = "checksum",
        workflow_preset: str = "",
        workflow_steps_json: str = "",
        project_op: Literal["both", "tree", "loc"] = "both",
        max_depth: int = 4,
        ignore_patterns: str = "",
        svg_op: Literal["optimize", "snippets", "inspect"] = "optimize",
        precision: int = 2,
        archive_op: Literal["list", "extract", "pack", "fix_zip"] = "list",
        pattern: str = "",
        source_encoding: str = "gbk",
        secondary_path: str = "",
        delete_extra: bool = False,
        use_hash: bool = False,
        top_n: int = 20,
        vault_op: Literal["encrypt", "decrypt"] = "encrypt",
        redact_mode: Literal["mask", "placeholder"] = "mask",
        snippet_op: Literal["list", "upsert", "delete"] = "list",
        query: str = "",
        title: str = "",
        tags: str = "",
        snippet_id: str = "",
        calc_op: Literal["math", "unit"] = "math",
        value: float = 1.0,
        unit_category: str = "css",
        from_unit: str = "px",
        to_unit: str = "",
        clip_op: Literal["list", "add", "detect", "clear"] = "list",
        watcher_op: Literal["list", "add", "delete", "scan_once", "start", "stop", "logs"] = "list",
        rule_id: str = "",
        search_op: Literal["search", "replace"] = "search",
        case_sensitive: bool = False,
        include_docs: bool = True,
        group_by: str = "",
        value_col: str = "",
        agg_op: Literal["sum", "avg", "count", "min", "max"] = "sum",
        chart_type: Literal["bar", "line", "pie"] = "bar",
        shamir_op: Literal["split", "combine", "audit_passwords"] = "split",
        total_shares: int = 5,
        min_shares: int = 3,
        hosts_op: Literal["read_hosts", "validate_hosts", "meeting_planner", "workdays"] = "validate_hosts",
        base_tz: str = "Asia/Shanghai",
        start_date: str = "",
        end_date: str = "",
        transfer_op: Literal["status", "start", "stop", "share_files", "set_clipboard"] = "status",
        port: int = 0,
        require_pin: bool = True,
        excel_op: Literal["inspect", "read_sheet", "export", "to_xlsx", "merge", "split"] = "inspect",
        sheet_name: str = "",
        target_format: str = "csv",
        monitor_op: Literal["snapshot", "interfaces", "processes"] = "snapshot",
        sort_by: Literal["cpu", "memory"] = "cpu",
        pptx_epub_op: Literal["inspect", "to_markdown", "extract_media", "md_to_pptx"] = "inspect",
        note_op: Literal["list", "get", "create", "update", "delete", "pin", "export"] = "list",
        note_id: str = "",
        reminder_op: Literal["list", "create", "toggle", "snooze", "delete", "history", "test_notify"] = "list",
        reminder_id: str = "",
        schedule_type: Literal["countdown", "once", "interval", "daily", "weekdays", "cron"] = "countdown",
        duration_seconds: int = 300,
        time_of_day: str = "09:00",
        cron_expr: str = "",
    ) -> str:
        """其他工具：图床/文件上传/ICP 查询/证件照/翻译/Windows 更新管理。"""
        try:
            cfg = get_config_service()
            if action == "translate":
                import asyncio
                svc = get_translate_service()
                result = asyncio.run(svc.translate(text, target_lang=target_lang, source_lang=source_lang))
                if result.get("code") != 200:
                    return fail(result.get("message", "翻译失败"))
                return ok({"translated": result.get("data", {}).get("text", ""), "source": text})
            if action == "image_to_url":
                ok2, data = others_ops.upload_image_to_url(resolve_input(input_path), expires_in)
                return ok(data) if ok2 else fail(str(data))
            if action == "file_to_url":
                ok2, data = others_ops.upload_file_to_url(resolve_input(input_path), storage_type, temp_hours)
                return ok(data) if ok2 else fail(str(data))
            if action == "windows_update":
                if windows_update_cmd == "status":
                    return ok(others_ops.windows_update_status())
                if windows_update_cmd == "disable":
                    ok2, msg = others_ops.windows_update_disable()
                    return ok({"message": msg}) if ok2 else fail(msg)
                ok2, msg = others_ops.windows_update_restore()
                return ok({"message": msg}) if ok2 else fail(msg)
            if action == "icp_query":
                import asyncio
                from services.icp_service import ICPService
                svc = ICPService(cfg)

                async def _query():
                    try:
                        return await svc.query_icp(query_type, domain or text)
                    finally:
                        await svc.close()

                result = asyncio.run(_query())
                if not result:
                    return fail("查询失败")
                return ok({"result": result, "formatted": svc.format_icp_result(result)})
            if action == "id_photo":
                src = resolve_input(input_path)
                out = resolve_output(src, output_path or None, suffix=".jpg")
                id_photo_process(cfg, src, out, photo_width, photo_height, bg_color)
                return ok({"output_path": str(out)})
            if action == "pdf_tool":
                from services.pdf_service import PdfService
                pdf = PdfService()
                if pdf_action == "merge":
                    paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "merged.pdf"
                    pdf.merge(paths, out)
                    return ok({"output_path": str(out)})
                if pdf_action == "images_to_pdf":
                    paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "images.pdf"
                    pdf.images_to_pdf(paths, out)
                    return ok({"output_path": str(out)})
                src = resolve_input(input_path)
                if pdf_action == "info":
                    return ok(pdf.get_info(src, password=password))
                if pdf_action == "split":
                    out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}_split"
                    outs = pdf.split(src, out_dir, page_ranges=page_ranges, every_n=every_n)
                    return ok({"output_paths": [str(p) for p in outs], "count": len(outs)})
                if pdf_action == "delete":
                    out = resolve_output(src, output_path or None, suffix=".pdf")
                    pdf.delete_pages(src, out, page_ranges)
                    return ok({"output_path": str(out)})
                if pdf_action == "rotate":
                    out = resolve_output(src, output_path or None, suffix=".pdf")
                    pdf.rotate_pages(src, out, angle=int(angle), page_ranges=page_ranges)
                    return ok({"output_path": str(out)})
                if pdf_action == "encrypt":
                    out = resolve_output(src, output_path or None, suffix=".pdf")
                    pdf.encrypt(src, out, password)
                    return ok({"output_path": str(out)})
                if pdf_action == "decrypt":
                    out = resolve_output(src, output_path or None, suffix=".pdf")
                    pdf.decrypt(src, out, password)
                    return ok({"output_path": str(out)})
                if pdf_action == "watermark":
                    out = resolve_output(src, output_path or None, suffix=".pdf")
                    pdf.add_watermark(src, out, text)
                    return ok({"output_path": str(out)})
                if pdf_action == "extract_text":
                    return ok(pdf.extract_text(src, page_ranges=page_ranges, password=password))
                if pdf_action == "extract_images":
                    out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}_images"
                    imgs = pdf.extract_images(src, out_dir, password=password)
                    return ok({"output_paths": [str(p) for p in imgs], "count": len(imgs)})
                return fail(f"未知 pdf_action: {pdf_action}")
            if action == "docx_tool":
                from services.docx_service import DocxService
                docx = DocxService()
                src = resolve_input(input_path)
                if docx_action == "info":
                    return ok(docx.get_info(src))
                if docx_action == "to_markdown":
                    out = resolve_output(src, output_path or None, suffix=".md") if output_path else None
                    md = docx.to_markdown(src, out)
                    return ok({"markdown": md, **({"output_path": str(out)} if out else {})})
                if docx_action == "to_html":
                    out = resolve_output(src, output_path or None, suffix=".html") if output_path else None
                    html_out = docx.to_html(src, out)
                    return ok({"html": html_out, **({"output_path": str(out)} if out else {})})
                if docx_action == "to_text":
                    out = resolve_output(src, output_path or None, suffix=".txt") if output_path else None
                    txt = docx.to_text(src, out)
                    return ok({"text": txt, **({"output_path": str(out)} if out else {})})
                if docx_action == "extract_images":
                    out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}_images"
                    imgs = docx.extract_images(src, out_dir)
                    return ok({"output_paths": [str(p) for p in imgs], "count": len(imgs)})
                if docx_action == "strip_metadata":
                    out = resolve_output(src, output_path or None, suffix="_clean.docx")
                    return ok(docx.strip_metadata(src, out))
                return fail(f"未知 docx_action: {docx_action}")
            if action == "batch_rename":
                from services.file_tools_service import FileToolsService
                paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                if not paths:
                    return fail("batch_rename 需要 input_paths")
                plan = FileToolsService.preview_batch_rename(
                    paths,
                    find_text=find_text,
                    replace_text=replace_text,
                    use_regex=use_regex,
                    prefix=prefix,
                    suffix=suffix,
                    numbering=numbering,
                )
                serializable = [
                    {
                        "src": str(item["src"]),
                        "dst": str(item["dst"]),
                        "changed": item["changed"],
                        "conflict": item["conflict"],
                        "error": item["error"],
                    }
                    for item in plan
                ]
                if dry_run:
                    return ok({"dry_run": True, "plan": serializable})
                res = FileToolsService.execute_batch_rename(plan)
                return ok({"dry_run": False, "count": res["count"], "renamed": [[str(s), str(d)] for s, d in res["renamed"]]})
            if action == "file_hash":
                from services.file_tools_service import FileToolsService
                if hash_action == "duplicates":
                    raw_paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    if not raw_paths:
                        return fail("duplicates 模式需要 input_paths 或 input_path")
                    return ok(FileToolsService.find_duplicate_files(raw_paths))
                return ok(FileToolsService.compute_file_hashes(resolve_input(input_path)))
            if action == "workflow":
                import json
                from services.workflow_service import WorkflowService
                wf = WorkflowService(cfg)
                steps = json.loads(workflow_steps_json) if workflow_steps_json.strip() else []
                if not steps and workflow_preset.strip():
                    for p in wf.list_presets():
                        if p["name"] == workflow_preset.strip():
                            steps = p["steps"]
                            break
                paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                out_dir = Path(output_path).expanduser().resolve() if output_path else None
                return ok(wf.run_workflow(steps, paths, output_dir=out_dir))
            if action == "project_stats":
                from services.project_svg_service import ProjectStatsService
                root = Path(input_path).expanduser().resolve()
                ignores = [p.strip() for p in ignore_patterns.split(",") if p.strip()] if ignore_patterns.strip() else None
                out: dict = {}
                if project_op in ("both", "tree"):
                    out["tree"] = ProjectStatsService.generate_tree(root, max_depth=int(max_depth), ignore_patterns=ignores)
                if project_op in ("both", "loc"):
                    out["stats"] = ProjectStatsService.analyze_code(root, ignore_patterns=ignores)
                return ok(out)
            if action == "svg_tool":
                from services.project_svg_service import SvgToolService
                from mcp_server.runtime import get_output_dir
                raw_svg = resolve_input(input_path).read_text(encoding="utf-8", errors="replace") if (input_path and not text.strip()) else text
                if svg_op == "inspect":
                    return ok(SvgToolService.inspect_svg(raw_svg))
                if svg_op == "snippets":
                    return ok(SvgToolService.svg_to_web_snippets(raw_svg))
                res = SvgToolService.optimize_svg(raw_svg, precision=int(precision))
                if output_path or input_path:
                    out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "optimized.svg"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(res["optimized"], encoding="utf-8")
                    res["output_path"] = str(out)
                return ok(res)
            if action == "archive_tool":
                from services.others_pro_service import OthersProService
                from mcp_server.runtime import get_output_dir
                if archive_op == "pack":
                    paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / "packed.zip"
                    fmt = "tar.gz" if str(out).endswith((".tar.gz", ".tgz")) else "zip"
                    return ok(OthersProService.pack_archive(paths, out, fmt=fmt))
                src = resolve_input(input_path)
                if archive_op == "extract":
                    out_dir = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"{src.stem}_extracted"
                    return ok(OthersProService.extract_archive(src, out_dir, pattern=pattern, fix_encoding=True, source_encoding=source_encoding))
                if archive_op == "fix_zip":
                    out = resolve_output(src, output_path or None, suffix="_utf8.zip")
                    return ok(OthersProService.fix_zip_encoding(src, out, source_encoding=source_encoding))
                return ok(OthersProService.list_archive(src, source_encoding=source_encoding))
            if action == "dir_sync":
                from services.others_pro_service import OthersProService
                return ok(OthersProService.sync_directories(
                    Path(input_path), Path(secondary_path), dry_run=dry_run, delete_extra=delete_extra, use_hash=use_hash,
                ))
            if action == "disk_analyzer":
                from services.others_pro_service import OthersProService
                return ok(OthersProService.analyze_disk_usage(Path(input_path), top_n=int(top_n)))
            if action == "file_encrypt":
                from services.others_pro_service import OthersProService
                src = resolve_input(input_path)
                if vault_op == "decrypt":
                    out = resolve_output(src, output_path or None, suffix="_decrypted")
                    return ok(OthersProService.decrypt_file(src, out, password))
                out = Path(output_path).expanduser().resolve() if output_path else src.parent / f"{src.name}.mtenc"
                return ok(OthersProService.encrypt_file(src, out, password))
            if action == "pii_redact":
                from services.others_pro_service import OthersProService
                return ok(OthersProService.redact_pii(text, mode=redact_mode))
            if action == "snippet_vault":
                from services.others_pro_service import SnippetVault
                vault = SnippetVault(Path(cfg.get_data_dir()) / "snippets.json")
                if snippet_op == "upsert":
                    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
                    return ok(vault.upsert_snippet(title=title, content=text, tags=tag_list, snippet_id=snippet_id))
                if snippet_op == "delete":
                    return ok({"deleted": vault.delete_snippet(snippet_id)})
                return ok({"snippets": vault.list_snippets(query=query)})
            if action == "unit_calc":
                from services.others_pro_service import OthersProService
                if calc_op == "unit":
                    return ok(OthersProService.convert_unit(value=value, category=unit_category, from_unit=from_unit, to_unit=to_unit))
                return ok(OthersProService.eval_math_expression(text))
            if action == "clipboard_history":
                from services.platform_productivity_service import ClipboardHistoryService
                svc = ClipboardHistoryService(cfg)
                if clip_op == "detect":
                    return ok({"actions": ClipboardHistoryService.detect_smart_actions(text)})
                if clip_op == "add":
                    return ok({"entry": svc.add_entry(text)})
                if clip_op == "clear":
                    return ok({"removed": svc.clear_unpinned()})
                return ok({"entries": svc.list_entries(query=query)})
            if action == "folder_watcher":
                global _MCP_FOLDER_WATCHER
                from services.platform_productivity_service import FolderWatcherService
                if _MCP_FOLDER_WATCHER is None:
                    _MCP_FOLDER_WATCHER = FolderWatcherService(cfg)
                if watcher_op == "add":
                    exts = [e.strip() for e in tags.split(",") if e.strip()] if tags.strip() else []
                    out_dir = output_path or str(get_output_dir() / "watcher_out")
                    rule = _MCP_FOLDER_WATCHER.add_rule(
                        name=title or "MCP 监控规则",
                        watch_dir=input_path,
                        output_dir=out_dir,
                        preset_name=workflow_preset or "图片发布优化",
                        extensions=exts,
                    )
                    return ok({"rule": rule})
                if watcher_op == "delete":
                    _MCP_FOLDER_WATCHER.delete_rule(rule_id)
                    return ok({"deleted": rule_id})
                if watcher_op == "scan_once":
                    return ok({"processed": _MCP_FOLDER_WATCHER.scan_once(), "logs": _MCP_FOLDER_WATCHER.get_logs()[:20]})
                if watcher_op == "start":
                    _MCP_FOLDER_WATCHER.start()
                    return ok({"running": _MCP_FOLDER_WATCHER.is_running})
                if watcher_op == "stop":
                    _MCP_FOLDER_WATCHER.stop()
                    return ok({"running": False})
                if watcher_op == "logs":
                    return ok({"logs": _MCP_FOLDER_WATCHER.get_logs()})
                return ok({"running": _MCP_FOLDER_WATCHER.is_running, "rules": _MCP_FOLDER_WATCHER.rules})
            if action == "fulltext_search":
                from services.others_advanced_service import OthersAdvancedService
                exts = [e.strip() for e in tags.split(",") if e.strip()] if tags.strip() else None
                root = Path(input_path).expanduser().resolve()
                if search_op == "replace":
                    return ok(OthersAdvancedService.replace_in_files(
                        root, query=query, replacement=replace_text, use_regex=use_regex,
                        case_sensitive=case_sensitive, extensions=exts, dry_run=dry_run,
                    ))
                return ok(OthersAdvancedService.search_files_content(
                    root, query=query, use_regex=use_regex, case_sensitive=case_sensitive,
                    extensions=exts, include_docs=include_docs,
                ))
            if action == "data_chart":
                from services.others_advanced_service import OthersAdvancedService
                raw_data = resolve_input(input_path).read_text(encoding="utf-8", errors="replace") if (input_path and not text.strip()) else text
                agg = OthersAdvancedService.aggregate_tabular_data(
                    raw_data, group_by=group_by, value_col=value_col, agg=agg_op, top_n=int(top_n or 12),
                )
                labels = [x["label"] for x in agg["items"]]
                values = [x["value"] for x in agg["items"]]
                out = Path(output_path).expanduser().resolve() if output_path else get_output_dir() / f"chart_{chart_type}.png"
                chart_res = OthersAdvancedService.render_chart_png(
                    labels, values, out, chart_type=chart_type, title=title or f"{agg['group_by']} ({agg['agg']})",
                )
                return ok({**agg, **chart_res})
            if action == "shamir_secret":
                from services.others_advanced_service import OthersAdvancedService
                if shamir_op == "combine":
                    shares = [ln.strip() for ln in text.splitlines() if ln.strip()]
                    return ok({"secret": OthersAdvancedService.shamir_combine(shares)})
                if shamir_op == "audit_passwords":
                    return ok({"results": OthersAdvancedService.audit_passwords(text)})
                shares = OthersAdvancedService.shamir_split(text, total_shares=int(total_shares), threshold=int(min_shares))
                res = {"shares": shares, "total_shares": int(total_shares), "min_shares": int(min_shares)}
                if output_path:
                    card_dir = Path(output_path).expanduser().resolve()
                    res["cards"] = OthersAdvancedService.render_shamir_cards(shares, card_dir, title=title or "MTools Emergency Key")
                return ok(res)
            if action == "hosts_timezone":
                from services.others_advanced_service import OthersAdvancedService
                if hosts_op == "read_hosts":
                    return ok({"path": str(OthersAdvancedService.get_system_hosts_path()), "content": OthersAdvancedService.read_system_hosts()})
                if hosts_op == "meeting_planner":
                    tzs = [t.strip() for t in text.split(",") if t.strip()] if text.strip() else None
                    return ok(OthersAdvancedService.world_meeting_planner(base_tz=base_tz or "Asia/Shanghai", target_tzs=tzs))
                if hosts_op == "workdays":
                    return ok(OthersAdvancedService.date_diff_workdays(start_date, end_date))
                raw_hosts = text if text.strip() else OthersAdvancedService.read_system_hosts()
                return ok(OthersAdvancedService.validate_hosts(raw_hosts))
            if action == "lan_transfer":
                global _MCP_LAN_TRANSFER
                from services.lan_transfer_service import LanTransferService
                out_base = Path(cfg.get_output_dir())
                if _MCP_LAN_TRANSFER is None:
                    _MCP_LAN_TRANSFER = LanTransferService(default_receive_dir=out_base / "lan_transfer")
                if transfer_op == "start":
                    recv = Path(output_path).expanduser().resolve() if output_path.strip() else (out_base / "lan_transfer")
                    return ok(_MCP_LAN_TRANSFER.start(receive_dir=recv, port=int(port or 0), require_pin=bool(require_pin)))
                if transfer_op == "stop":
                    _MCP_LAN_TRANSFER.stop()
                    return ok({"running": False})
                if transfer_op == "share_files":
                    paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    return ok({"added": _MCP_LAN_TRANSFER.add_shared_files(paths), **_MCP_LAN_TRANSFER.get_snapshot()})
                if transfer_op == "set_clipboard":
                    _MCP_LAN_TRANSFER.set_clipboard(text)
                    return ok(_MCP_LAN_TRANSFER.get_snapshot())
                return ok(_MCP_LAN_TRANSFER.get_snapshot())
            if action == "excel_tool":
                from services.excel_service import ExcelService
                out_base = Path(cfg.get_output_dir())
                if excel_op == "to_xlsx":
                    raw_txt = resolve_input(input_path).read_text(encoding="utf-8-sig", errors="replace") if (input_path.strip() and not text.strip()) else text
                    out = Path(output_path).expanduser().resolve() if output_path.strip() else (out_base / "converted.xlsx")
                    return ok(ExcelService.tabular_to_xlsx(raw_txt, out, sheet_name=sheet_name or "Sheet1"))
                if excel_op == "merge":
                    paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    out = Path(output_path).expanduser().resolve() if output_path.strip() else (out_base / "merged.xlsx")
                    m_mode = "separate_sheets" if target_format == "separate_sheets" else "append_rows"
                    return ok(ExcelService.merge_files_to_xlsx(paths, out, mode=m_mode))
                src = resolve_input(input_path)
                if excel_op == "read_sheet":
                    return ok(ExcelService.read_sheet(src, sheet_name=sheet_name or None, max_rows=int(top_n) if top_n != 20 else 200))
                if excel_op == "export":
                    exported = ExcelService.export_sheet(src, fmt=target_format or "csv", sheet_name=sheet_name or None)
                    if output_path.strip():
                        out = Path(output_path).expanduser().resolve()
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_text(exported, encoding="utf-8-sig" if (target_format or "csv") == "csv" else "utf-8")
                        return ok({"output_path": str(out), "content": exported})
                    return ok({"content": exported})
                if excel_op == "split":
                    out_dir = Path(output_path).expanduser().resolve() if output_path.strip() else (out_base / f"{src.stem}_split")
                    return ok(ExcelService.split_xlsx_by_column(src, group_by or query, out_dir, sheet_name=sheet_name or None))
                return ok(ExcelService.inspect_workbook(src))
            if action == "system_monitor":
                from services.system_monitor_service import SystemMonitorService
                smsvc = SystemMonitorService()
                if monitor_op == "interfaces":
                    return ok({"interfaces": smsvc.list_network_interfaces()})
                if monitor_op == "processes":
                    return ok({"processes": smsvc.list_top_processes(top_n=int(top_n), sort_by=sort_by, query=query)})
                return ok(smsvc.sample_snapshot(top_n=int(top_n), sort_by=sort_by, query=query))
            if action == "pptx_epub_tool":
                from services.pptx_epub_service import PptxEpubService
                out_base = Path(cfg.get_output_dir())
                if pptx_epub_op == "md_to_pptx":
                    raw_md = resolve_input(input_path).read_text(encoding="utf-8", errors="replace") if (input_path.strip() and not text.strip()) else text
                    out = Path(output_path).expanduser().resolve() if output_path.strip() else (out_base / "generated.pptx")
                    return ok(PptxEpubService.generate_pptx_from_markdown(raw_md, out))
                src = resolve_input(input_path)
                if pptx_epub_op == "extract_media":
                    out_dir = Path(output_path).expanduser().resolve() if output_path.strip() else (out_base / f"{src.stem}_media")
                    return ok(PptxEpubService.extract_media_files(src, out_dir))
                doc_info = PptxEpubService.inspect_document(src)
                if pptx_epub_op == "to_markdown":
                    if output_path.strip():
                        out = Path(output_path).expanduser().resolve()
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_text(doc_info["markdown"], encoding="utf-8")
                        return ok({"output_path": str(out), "markdown": doc_info["markdown"]})
                    return ok({"markdown": doc_info["markdown"]})
                return ok(doc_info)
            if action == "notepad":
                from services.notepad_service import NotepadService

                nsvc = NotepadService.instance(cfg)
                if note_op == "list":
                    return ok({"notes": nsvc.list_notes(query=query, color_tag=tags), "active_id": nsvc.active_id})
                if note_op == "get":
                    target_id = note_id or nsvc.active_id
                    found = nsvc.get_note(target_id) if target_id else nsvc.get_or_create_active_note()
                    return ok({"note": found}) if found else fail(f"未找到笔记: {target_id}")
                if note_op == "create":
                    created = nsvc.create_note(title=title, content=text, color_tag=tags or "default")
                    return ok({"note": created})
                if note_op == "update":
                    target_id = note_id or nsvc.active_id
                    if not target_id:
                        return fail("请提供 note_id")
                    upd = nsvc.update_note(
                        target_id,
                        title=title if title else None,
                        content=text,
                        color_tag=tags if tags else None,
                    )
                    return ok({"note": upd}) if upd else fail(f"未找到笔记: {target_id}")
                if note_op == "pin":
                    target_id = note_id or nsvc.active_id
                    upd = nsvc.toggle_pin(target_id) if target_id else None
                    return ok({"note": upd}) if upd else fail(f"未找到笔记: {target_id}")
                if note_op == "delete":
                    if not note_id:
                        return fail("请提供 note_id")
                    return ok({"deleted": nsvc.delete_note(note_id), "note_id": note_id})
                if note_op == "export":
                    target_id = note_id or nsvc.active_id
                    if not target_id or not output_path.strip():
                        return fail("请提供 note_id 与 output_path")
                    out = nsvc.export_note(target_id, Path(output_path).expanduser().resolve())
                    return ok({"output_path": str(out)})
                return fail(f"未知 note_op: {note_op}")
            if action == "reminder":
                from services.reminder_service import ReminderService

                rsvc = ReminderService.instance(cfg)
                if reminder_op == "list":
                    return ok({"reminders": rsvc.list_reminders(), "active_count": rsvc.active_pending_count()})
                if reminder_op == "history":
                    return ok({"history": rsvc.list_history()})
                if reminder_op == "create":
                    created = rsvc.create_reminder(
                        title=title or "定时提醒",
                        message=text,
                        schedule_type=schedule_type,
                        duration_seconds=int(duration_seconds),
                        interval_seconds=max(10, int(duration_seconds)),
                        time_of_day=time_of_day,
                        target_date=start_date,
                        cron_expr=cron_expr,
                    )
                    return ok({"reminder": created})
                if reminder_op == "toggle":
                    if not reminder_id:
                        return fail("请提供 reminder_id")
                    upd = rsvc.toggle_reminder(reminder_id)
                    return ok({"reminder": upd}) if upd else fail(f"未找到提醒: {reminder_id}")
                if reminder_op == "snooze":
                    if not reminder_id:
                        return fail("请提供 reminder_id")
                    mins = max(1, int(duration_seconds // 60) if duration_seconds >= 60 else 5)
                    upd = rsvc.snooze_reminder(reminder_id, minutes=mins)
                    return ok({"reminder": upd}) if upd else fail(f"未找到提醒: {reminder_id}")
                if reminder_op == "delete":
                    if not reminder_id:
                        return fail("请提供 reminder_id")
                    return ok({"deleted": rsvc.delete_reminder(reminder_id), "reminder_id": reminder_id})
                if reminder_op == "test_notify":
                    res = rsvc.send_test_notification(
                        title=title or "MTools 定时提醒",
                        message=text or "桌面通知送达成功",
                    )
                    return ok({"delivery": res})
                return fail(f"未知 reminder_op: {reminder_op}")
            if action == "screen_pin":
                from services.screen_overlay_service import ScreenPinManager
                mgr = ScreenPinManager(get_config_service())
                return ok({"pins": mgr.list_pins(), "note": "悬浮置顶贴图与标注请在桌面 GUI 使用"})
            if action == "screen_ruler_picker":
                from services.screen_overlay_service import format_color_codes
                hx = (text or "#3B82F6").strip().lstrip("#")
                if len(hx) == 3:
                    hx = "".join(c * 2 for c in hx)
                if len(hx) == 6:
                    r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
                    return ok(format_color_codes(r, g, b))
                return fail("请传入有效的 6 位或 3 位 HEX 颜色（如 #3B82F6）")
            if action == "invoice_extractor":
                from services.invoice_extractor_service import InvoiceExtractorService, parse_invoice_text
                svc = InvoiceExtractorService()
                if input_paths or input_path:
                    paths = [resolve_input(p.strip()) for p in (input_paths or input_path).split(",") if p.strip()]
                    recs = svc.extract_batch(paths)
                    out = None
                    if output_path:
                        out = svc.export_to_excel(recs, Path(output_path).expanduser().resolve())
                    return ok({"count": len(recs), "excel_path": str(out) if out else "", "records": [r.to_dict() for r in recs]})
                if text:
                    return ok({"record": parse_invoice_text(text).to_dict()})
                return fail("请提供 input_paths（PDF/图片路径，逗号分隔）或 text")
            return fail(f"未知 action: {action}")
        except Exception as exc:
            return fail(str(exc))

    return mtools_others


def _mtools_ai_subtitle_fix_impl():
    async def mtools_ai_subtitle_fix(
        text: Annotated[str, Field(default="", description="待修复的纯文本（与 segments_json 二选一）")] = "",
        segments_json: Annotated[
            str,
            Field(default="", description='分段 JSON 数组，如 [{"text":"...","start":0,"end":1.2}]，保留时间轴'),
        ] = "",
        base_url: Annotated[str, Field(default="", description="OpenAI 兼容 API 地址，如 https://api.openai.com/v1")] = "",
        api_key: Annotated[str, Field(default="", description="API Key")] = "",
        model: Annotated[str, Field(default="", description="模型名称，如 gpt-4o-mini")] = "",
        language: Annotated[str, Field(default="zh", description="字幕语言，如 zh / en")] = "zh",
        output_path: Annotated[str, Field(default="", description="可选：写出修复后的 SRT 路径")] = "",
    ) -> str:
        """AI 字幕修复/润色。优先传 segments_json 以保留时间戳。"""
        try:
            import json
            from pathlib import Path
            from services.ai_subtitle_fix_service import AISubtitleFixService
            from utils.subtitle_utils import segments_to_srt

            ai = AISubtitleFixService(base_url, api_key, model)
            if not ai.is_configured():
                return fail("请提供 base_url、api_key、model")

            if segments_json.strip():
                segments = json.loads(segments_json)
                if not isinstance(segments, list):
                    return fail("segments_json 必须是数组")
                fixed_segs = ai.fix_segments(segments, language)
                srt = segments_to_srt(fixed_segs)
                result = {"segments": fixed_segs, "content": srt, "count": len(fixed_segs)}
                if output_path:
                    out = Path(output_path).expanduser().resolve()
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(srt, encoding="utf-8")
                    result["output_path"] = str(out)
                return ok(result)

            if not text.strip():
                return fail("请提供 text 或 segments_json")
            fixed = ai.fix_plain_text(text, language)
            return ok({"fixed": fixed})
        except Exception as exc:
            return fail(str(exc))

    return mtools_ai_subtitle_fix
