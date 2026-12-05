# -*- coding: utf-8 -*-
"""端到端真实场景回归测试：覆盖 Mermaid DDL、ID 工具、cURL、Docker、.properties、JS 压缩、中文 PII 脱敏与 FFmpeg 8 媒体处理。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from services.dev_binary_git_service import DevBinaryGitService
from services.dev_data_service import DevDataService
from services.dev_extra_service import DevExtraService
from services.dev_ops_service import DevOpsService
from services.ffmpeg_service import FFmpegService
from services.media_creative_service import MediaCreativeService
from services.media_edit_service import MediaEditService
from services.others_pro_service import OthersProService


def test_mermaid_ddl_real_mysql_and_postgres():
    sql = """
    -- MySQL 生产表结构
    CREATE TABLE IF NOT EXISTS `shop`.`orders` (
        `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键',
        `order_no` VARCHAR(64) NOT NULL COMMENT '订单号, 唯一',
        PRIMARY KEY (`id`),
        UNIQUE KEY `uk_order_no` (`order_no`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

    CREATE TABLE order_items (
        id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        order_id   BIGINT UNSIGNED NOT NULL,
        product_id BIGINT UNSIGNED NOT NULL,
        sku_name   VARCHAR(255)    NOT NULL COMMENT '下单时商品快照名',
        price      DECIMAL(10,2)   NOT NULL COMMENT '下单时单价',
        quantity   INT UNSIGNED    NOT NULL DEFAULT 1,
        subtotal   DECIMAL(12,2)   GENERATED ALWAYS AS (price * quantity) STORED COMMENT '小计，自动计算',
        PRIMARY KEY (id),
        KEY idx_order (order_id),
        CONSTRAINT fk_items_order FOREIGN KEY (order_id)
            REFERENCES orders (id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='订单明细';

    CREATE TABLE public.shipments (
        id SERIAL PRIMARY KEY,
        order_id BIGINT NOT NULL,
        tracking_no CHARACTER VARYING(128) UNIQUE,
        shipped_at TIMESTAMP WITH TIME ZONE
    );
    ALTER TABLE public.shipments ADD CONSTRAINT fk_ship_order FOREIGN KEY (order_id) REFERENCES public.orders (id);
    """
    er = DevBinaryGitService.ddl_to_mermaid_er(sql)
    assert "erDiagram" in er
    assert "orders {" in er and "order_items {" in er and "shipments {" in er
    assert "bigint id PK" in er
    assert "bigint order_id FK" in er
    assert "varchar order_no UK" in er
    assert 'varchar sku_name "下单时商品快照名"' in er
    assert 'decimal price "下单时单价"' in er
    assert 'decimal subtotal "小计，自动计算"' in er
    assert "timestamptz shipped_at" in er
    assert 'orders ||--o{ order_items : "order_id"' in er
    assert 'orders ||--o{ shipments : "order_id"' in er
    # 支持不带末尾分号的 DDL
    er_no_semi = DevBinaryGitService.ddl_to_mermaid_er("CREATE TABLE demo (id INT PRIMARY KEY, name VARCHAR(50)) ENGINE=InnoDB")
    assert "demo {" in er_no_semi and "int id PK" in er_no_semi


def test_id_generate_and_inspect_all_supported_types():
    for kind in ("uuid7", "ulid", "snowflake", "objectid", "nanoid", "uuid1", "uuid4"):
        ids = DevOpsService.generate_ids(kind=kind, count=2)
        assert len(ids) == 2
        info = DevOpsService.inspect_id(ids[0])
        assert info["canonical"]
        if kind in ("uuid7", "ulid", "snowflake", "objectid", "uuid1"):
            assert info["has_timestamp"] is True
            assert "datetime_utc" in info and "datetime_local" in info
        else:
            assert info["has_timestamp"] is False

    # KSUID + 无连字符 UUID + urn:uuid + 超大 19 位整数防溢出
    assert DevOpsService.inspect_id("0ujtsYcgvSTl8PAuAdqWYSMnLOv")["type"] == "KSUID"
    assert DevOpsService.inspect_id("550e8400e29b41d4a716446655440000")["type"] == "UUID v4"
    assert DevOpsService.inspect_id("urn:uuid:550e8400-e29b-41d4-a716-446655440000")["type"] == "UUID v4"
    huge = DevOpsService.inspect_id("9999999999999999999")
    assert huge["type"] == "Snowflake (64-bit)"


def test_curl_auth_multipart_and_clean_js_fetch():
    svc = DevExtraService()
    py_auth = svc.curl_to_code('curl -u admin:s3cr3t "https://api.example.com/me"', target="python_httpx")
    assert "auth=('admin', 's3cr3t')" in py_auth

    js_auth = svc.curl_to_code('curl -u admin:s3cr3t "https://api.example.com/me"', target="js_fetch")
    assert "Basic " in js_auth

    py_form = svc.curl_to_code('curl -F "file=@photo.jpg" -F "title=test" https://api.example.com/upload', target="python_httpx")
    assert "files=" in py_form and "photo.jpg" in py_form and "title" in py_form

    js_post = svc.curl_to_code('curl -X POST https://api.example.com/hook --data-binary \'{"a":1}\'', target="js_fetch")
    assert "\n," not in js_post and '"body"' in js_post


def test_docker_compose_long_syntax_ports_and_volumes():
    comp = """services:
  api:
    image: node:20
    ports:
      - target: 3000
        published: 8080
        host_ip: 127.0.0.1
    volumes:
      - type: bind
        source: ./app
        target: /srv/app
        read_only: true
"""
    cmd = DevOpsService.compose_to_docker_run(comp)
    assert "-p 127.0.0.1:8080:3000" in cmd
    assert "-v ./app:/srv/app:ro" in cmd


def test_properties_unicode_escape_and_js_minifier():
    parsed = json.loads(
        DevDataService.env_convert(
            "app.name: MyApp\napp.title=\\u4e2d\\u6587\n",
            source_format="properties",
            target_format="json",
        )
    )
    assert parsed["app.name"] == "MyApp"
    assert parsed["app.title"] == "中文"

    js_out = DevOpsService.minify_js(
        'const api = "https://example.com/a//b"; // trailing comment\n'
        "const re = /https?:\\/\\//g; /* inline block */\n"
        "return api;\n"
    )
    assert "https://example.com/a//b" in js_out
    assert "/https?:\\/\\//g" in js_out
    assert "trailing comment" not in js_out
    assert "inline block" not in js_out


def test_pii_redact_cjk_adjacent():
    raw = "手机13912345678 邮箱a@b.cn 身份证11010119900101123X 密钥sk-proj-abcdef1234567890abcdef 内网192.168.1.55"
    res = OthersProService.redact_pii(raw)
    assert res["total_redacted"] == 5
    for token in ("13912345678", "a@b.cn", "11010119900101123X", "sk-proj-", "192.168.1.55"):
        assert token not in res["redacted"]


def test_media_silence_remove_webp_fallback_and_short_split(tmp_path: Path):
    ff = FFmpegService()
    ffmpeg = ff.get_ffmpeg_path()
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    me = MediaEditService(ff)
    mc = MediaCreativeService(ff)

    wav = tmp_path / "speech.wav"
    subprocess.run([
        ffmpeg, "-y",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=1.5",
        "-f", "lavfi", "-i", "sine=frequency=660:duration=1",
        "-filter_complex", "[0:a]aformat=sample_fmts=s16:channel_layouts=stereo:sample_rates=44100[a0];[1:a]aformat=sample_fmts=s16:channel_layouts=stereo:sample_rates=44100[a1];[2:a]aformat=sample_fmts=s16:channel_layouts=stereo:sample_rates=44100[a2];[a0][a1][a2]concat=n=3:v=0:a=1[out]",
        "-map", "[out]", str(wav),
    ], check=True, capture_output=True)

    nosil = tmp_path / "nosil.wav"
    r_ns = me.remove_silence(wav, nosil, noise_db=-35, min_silence=0.5)
    assert nosil.is_file() and r_ns["removed_duration"] > 0.5

    mp4 = tmp_path / "clip.mp4"
    subprocess.run([
        ffmpeg, "-y", "-f", "lavfi", "-i", "testsrc=duration=1.5:size=200x120:rate=8",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4),
    ], check=True, capture_output=True)
    webp = tmp_path / "clip.webp"
    me.video_to_webp(mp4, webp, fps=6, width=160)
    assert webp.is_file() and webp.stat().st_size > 500

    sp_dir = tmp_path / "split"
    r_sp = mc.split_audio_fixed(wav, sp_dir, segment_seconds=2)
    assert r_sp["count"] == 2


def test_all_new_views_have_no_unawaited_lambda_or_invalid_run_task():
    """静态守护：防止 lambda 直接调用 async def 或向 page.run_task 传入 lambda/协程对象（Flet 1.0.5 会静默失效或抛 AssertionError）。"""
    import ast

    views_root = Path(__file__).resolve().parent.parent / "src" / "views"
    problems: list[str] = []
    for py in sorted(views_root.rglob("*_view.py")):
        txt = py.read_text(encoding="utf-8")
        tree = ast.parse(txt)
        async_methods = {n.name for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)}

        for node in ast.walk(tree):
            # 1. lambda 直接调用 async def（未通过 run_task 调度）
            if isinstance(node, ast.Lambda):
                for sub in ast.walk(node.body):
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                        if sub.func.attr in async_methods:
                            problems.append(f"{py.name}:L{node.lineno} lambda calls async def {sub.func.attr}() directly")
            # 2. page.run_task(lambda ...) 或 page.run_task(foo())
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run_task":
                if node.args and isinstance(node.args[0], (ast.Lambda, ast.Call)):
                    problems.append(f"{py.name}:L{node.lineno} run_task() passed non-coroutine-function arg")

    assert problems == [], "发现 Flet 1.0.5 异步回调缺陷:\n" + "\n".join(problems)


def test_modified_views_empty_click_and_mode_switch_safety(tmp_path):
    """守护回归：空输入点击主按钮不产生 Path('.')/FFmpeg 原始报错，模式下拉切换动态显隐无异常。"""
    import asyncio
    import importlib
    import inspect
    import flet as ft
    from services.config_service import ConfigService
    from services.ffmpeg_service import FFmpegService
    from services.image_service import ImageService

    class _DummyPage:
        def __init__(self, loop):
            self._loop = loop
            self.overlay = []
            self.dialogs = []
            self.width = 1020
            self.height = 680
            self.theme_mode = ft.ThemeMode.DARK
            self.tasks = []

        def update(self):
            pass

        def show_dialog(self, dlg):
            self.dialogs.append(dlg)

        def pop_dialog(self):
            if self.dialogs:
                self.dialogs.pop()

        def run_task(self, fn, *args, **kwargs):
            t = self._loop.create_task(fn(*args, **kwargs))
            self.tasks.append(t)
            return t

        async def drain(self):
            if not self.tasks:
                return
            batch = list(self.tasks)
            self.tasks.clear()
            done, pending = await asyncio.wait(batch, timeout=1.5)
            for p in pending:
                p.cancel()
            for d in done:
                try:
                    d.result()
                except Exception:
                    pass

    def _walk(ctrl):
        if ctrl is None:
            return
        yield ctrl
        if hasattr(ctrl, "content") and ctrl.content is not None:
            yield from _walk(ctrl.content)
        if hasattr(ctrl, "controls") and ctrl.controls:
            for ch in list(ctrl.controls):
                yield from _walk(ch)

    targets = [
        "views.dev_tools.git_changelog_view",
        "views.dev_tools.web_css_tool_view",
        "views.dev_tools.keygen_view",
        "views.dev_tools.totp_tool_view",
        "views.image.blind_watermark_view",
        "views.image.image_diff_view",
        "views.image.image_filter_view",
        "views.image.image_palette_view",
        "views.image.social_ascii_view",
        "views.image.sprite_sheet_view",
        "views.image.subtitle_long_view",
        "views.media.audio_effects_view",
        "views.media.audio_split_view",
        "views.media.subtitle_tool_view",
        "views.media.video_bgm_mix_view",
        "views.media.video_compose_fx_view",
        "views.media.video_contact_sheet_view",
        "views.media.video_transform_view",
        "views.others.archive_tool_view",
        "views.others.dir_sync_view",
        "views.others.disk_analyzer_view",
        "views.others.file_encrypt_view",
        "views.others.hosts_timezone_view",
        "views.others.project_stats_view",
        "views.others.shamir_secret_view",
        "views.others.unit_calc_view",
        "views.others.workflow_view",
    ]

    async def _run():
        loop = asyncio.get_running_loop()
        cfg = ConfigService()
        cfg.get_data_dir = lambda: tmp_path / "data"
        cfg.get_output_dir = lambda: tmp_path / "out"
        (tmp_path / "data").mkdir(exist_ok=True)
        (tmp_path / "out").mkdir(exist_ok=True)
        ff = FFmpegService()
        img_svc = ImageService(cfg)

        for mod_name in targets:
            mod = importlib.import_module(mod_name)
            cls = next(
                o for _, o in inspect.getmembers(mod, inspect.isclass)
                if o.__module__ == mod_name and issubclass(o, ft.Container)
            )
            page = _DummyPage(loop)
            sig = inspect.signature(cls.__init__)
            kw = {
                k: (page if k == "page" else cfg if k == "config_service" else ff if k == "ffmpeg_service" else img_svc if k == "image_service" else (lambda: None))
                for k in sig.parameters
                if k != "self"
            }
            view = cls(**kw)
            await page.drain()

            mdd = getattr(view, "mode_dropdown", None)
            if isinstance(mdd, ft.Dropdown) and mdd.on_select and mdd.options:
                for opt in mdd.options:
                    mdd.value = opt.key
                    r = mdd.on_select(None)
                    if inspect.isawaitable(r):
                        await r
                    await page.drain()

            for btn in _walk(view):
                if isinstance(btn, ft.FilledButton) and btn.on_click and not btn.disabled:
                    label = btn.content if isinstance(btn.content, str) else ""
                    if any(w in label for w in ("扫描", "分析", "刷新", "启动")):
                        continue
                    r = btn.on_click(None)
                    if inspect.isawaitable(r):
                        await r
                    await page.drain()
                    for c in _walk(view):
                        if isinstance(c, ft.TextField) and c.read_only and c.value:
                            val = str(c.value)
                            for bad in ("Is a directory", "Errno", "不存在: .", "enable-lib", "Traceback"):
                                assert bad not in val, f"{mod_name} 空输入触发原始错误: {val[:120]!r}"
                    break
            if hasattr(view, "cleanup"):
                view.cleanup()

    asyncio.run(_run())


