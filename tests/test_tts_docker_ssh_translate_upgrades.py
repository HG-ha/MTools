# -*- coding: utf-8 -*-
"""针对全模型 TTS 音色/Kokoro 中文合成、音视频内联进度条、Docker 多标签终端、SSH Config 导入与原位截图翻译的专项测试。"""

from __future__ import annotations

import asyncio
import sys
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import flet as ft
import numpy as np
from PIL import Image, ImageDraw

from components.inline_media_player import (
    MEDIA_PLAYER_HUB,
    build_inline_audio_player,
    build_inline_video_player,
    stop_all_inline_media_players,
)
from services._local_ai_engine.kokoro_g2p import (
    concat_wav_files,
    convert_zh_bilingual_to_kokoro_ipa,
    has_cjk_text,
    normalize_zh_numbers,
    pick_default_kokoro_voice,
    split_kokoro_ipa_chunks,
)
from services.docker_panel_service import DockerPanelService
from services.remote_manager_service import RemoteManagerService
from services.translate_service import TranslateService, resolve_smart_target_lang
from tests.test_ui_layout_audit import _make_fake_page, _walk_layout_violations
from utils.screen_translate_overlay import (
    merge_ocr_line_boxes,
    render_inplace_translated_image,
)
from views.ai._local_ai.helpers import (
    delete_voice_preset,
    format_embedded_voice_option,
    list_saved_voice_presets,
    save_voice_preset,
    update_voice_preset,
)
from views.ai.local_ai_view import LocalAiView
from views.dev_tools.docker_panel_view import DockerPanelView
from views.dev_tools.remote_manager_view import RemoteManagerView


def _write_dummy_wav(path: Path, seconds: float = 0.5, sr: int = 24000) -> Path:
    n = max(1, int(seconds * sr))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x10\x00" * n)
    return path


def test_kokoro_g2p_and_universal_voice_formatting(tmp_path: Path) -> None:
    assert has_cjk_text("从前有座山") is True
    assert has_cjk_text("Hello world") is False
    assert "二零二六年" in normalize_zh_numbers("2026年12月")
    assert "百分之十五点五" in normalize_zh_numbers("增长15.5%")

    # 构造离线中文小词典，零网络依赖验证中英数混合 G2P
    cache_dir = tmp_path / "models" / "gguf" / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "kokoro_lexicon_zh.txt").write_text(
        "从前 ʦʰʊ↗ŋ ʨʰjɛ↗n\n"
        "有 jou↓\n"
        "座 ʦwo↘\n"
        "山 ʂa→n\n"
        "二 ɚ↘\n"
        "零 lɪ↗ŋ\n",
        encoding="utf-8",
    )
    ipa = convert_zh_bilingual_to_kokoro_ipa("从前有20座山，AI!", data_dir=tmp_path)
    assert "ʦʰʊ↗ŋ" in ipa
    assert "ʂa→n" in ipa
    assert "," in ipa and "!" in ipa
    assert all(not ("\u4e00" <= c <= "\u9fff") for c in ipa)

    long_ipa = " , ".join([ipa] * 30)
    chunks = split_kokoro_ipa_chunks(long_ipa, max_chars=120)
    assert len(chunks) >= 2
    assert all(len(c) <= 130 for c in chunks)

    w1 = _write_dummy_wav(tmp_path / "a.wav", 0.2)
    w2 = _write_dummy_wav(tmp_path / "b.wav", 0.3)
    merged = tmp_path / "out.wav"
    concat_wav_files([w1, w2], merged)
    with wave.open(str(merged), "rb") as wf:
        assert wf.getnframes() / float(wf.getframerate()) >= 0.5

    voices = ["af_heart", "zf_xiaoxiao", "zm_yunxi", "jf_alpha"]
    assert pick_default_kokoro_voice(voices, prefer_zh=True) == "zf_xiaoxiao"
    assert pick_default_kokoro_voice(voices, prefer_zh=False, prefer_ja=True) == "jf_alpha"
    assert pick_default_kokoro_voice(voices, prefer_zh=False, prefer_ja=False) == "af_heart"

    # 验证多架构预置音色可读标签（Kokoro / Qwen3-TTS CustomVoice / Pocket-TTS / Orpheus）
    r_zh, lbl_zh = format_embedded_voice_option("zf_xiaoxiao")
    r_en, lbl_en = format_embedded_voice_option("af_heart")
    _, lbl_qwen = format_embedded_voice_option("vivian")
    _, lbl_pocket = format_embedded_voice_option("marius")
    _, lbl_orpheus = format_embedded_voice_option("tara")
    assert r_zh < r_en
    assert "晓晓" in lbl_zh
    assert "Heart" in lbl_en
    assert "Vivian" in lbl_qwen
    assert "Marius" in lbl_pocket
    assert "Tara" in lbl_orpheus


def test_saved_voice_preset_library_crud(tmp_path: Path) -> None:
    sample = _write_dummy_wav(tmp_path / "ref_speaker.wav", 1.2)
    saved = save_voice_preset(tmp_path, "温柔女声旁白", sample, ref_text="你好，欢迎使用本地语音工作台")
    assert Path(saved["audio_path"]).is_file()

    presets = list_saved_voice_presets(tmp_path)
    assert len(presets) == 1
    assert presets[0]["name"] == "温柔女声旁白"
    assert presets[0]["ref_text"] == "你好，欢迎使用本地语音工作台"

    assert update_voice_preset(tmp_path, saved["id"], "纪录片男中音", "星辰大海的征途") is True
    presets2 = list_saved_voice_presets(tmp_path)
    assert presets2[0]["name"] == "纪录片男中音"
    assert presets2[0]["ref_text"] == "星辰大海的征途"

    # 验证 LocalAiView「存入音色库」弹窗、「媒体库 → 音色库」管理列表与「编辑音色」弹窗全链路无报错无布局冲突
    cfg = MagicMock()
    cfg.get_data_dir.return_value = tmp_path
    cfg.get_output_dir.return_value = tmp_path / "outputs"
    cfg.get_config_value.side_effect = lambda _k, default=None: default
    page = _make_fake_page()
    shown = []
    page.show_dialog = lambda d: shown.append(d)
    page.pop_dialog = lambda: shown.pop() if shown else None

    lview = LocalAiView(page, cfg)
    lview._open_save_voice_preset_dialog(audio_path=str(sample), default_ref_text="测试台词")
    assert len(shown) == 1
    assert _walk_layout_violations(shown[0]) == []
    shown.clear()

    lview._open_voice_library_tab()
    assert lview._active_mode == "media"
    assert lview._media_category == "voice_preset"
    voice_items = [it for it in lview._filtered_media_items() if it["kind"] == "voice_preset"]
    assert len(voice_items) == 1
    assert voice_items[0]["name"] == "纪录片男中音"
    assert _walk_layout_violations(lview) == []

    lview._open_edit_voice_preset_dialog(voice_items[0])
    assert len(shown) == 1
    assert _walk_layout_violations(shown[0]) == []

    assert delete_voice_preset(tmp_path, saved["id"]) is True
    assert list_saved_voice_presets(tmp_path) == []


def test_inline_audio_and_video_player_progress_bars(tmp_path: Path) -> None:
    import cv2

    page = _make_fake_page()
    wav_p = _write_dummy_wav(tmp_path / "clip.wav", 1.5)
    aud_ctrl = build_inline_audio_player(page, wav_p, duration_s=1.5)
    assert _walk_layout_violations(aud_ctrl) == []

    # 创建微型测试 MP4 视频验证视频内联进度条
    mp4_p = tmp_path / "demo.mp4"
    writer = cv2.VideoWriter(str(mp4_p), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (160, 96))
    for i in range(12):
        frame = np.full((96, 160, 3), i * 15, dtype=np.uint8)
        writer.write(frame)
    writer.release()

    opened_full = []
    vid_ctrl = build_inline_video_player(
        page,
        mp4_p,
        height=180,
        on_open_fullscreen=lambda: opened_full.append(True),
    )
    assert _walk_layout_violations(vid_ctrl) == []
    stop_all_inline_media_players()
    assert len(MEDIA_PLAYER_HUB._slots) == 0


def test_docker_terminal_cursor_multitab_and_foreground_launch() -> None:
    # 1. 验证 macOS 系统终端打开包含 activate 置顶指令
    svc = DockerPanelService()
    with patch.object(sys, "platform", "darwin"), patch("services.docker_panel_service.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        msg = svc.open_external_container_terminal("d85043796cd9", shell="/bin/sh")
        assert "Terminal" in msg
        called_argv = mock_run.call_args[0][0]
        assert called_argv[0] == "osascript"
        assert "activate" in called_argv[2]
        assert "do script" in called_argv[2]

    # 2. 验证内嵌终端不间断空格块状光标 (\u00a0) 与多标签页并行生命周期
    page = _make_fake_page()
    view = DockerPanelView(page)
    view._detail_tab = "terminal"

    fake_ptys = []

    def _fake_pty_factory(*args, **kwargs):
        m = MagicMock()
        m.is_running = True
        m._exit_code = None
        m.screen = MagicMock()
        m.screen.cols = 100
        m.screen.rows = 22
        m.screen.render_cursor_parts.return_value = ("d85043796cd9:/# ", " ", "", 1)
        fake_ptys.append(m)
        return m

    with patch("views.dev_tools.docker_panel_view.SshPtySession", side_effect=_fake_pty_factory), patch.object(
        view.service, "build_exec_pty_argv", side_effect=lambda cid, shell="auto": ["docker", "exec", "-i", cid, "/bin/sh"]
    ):
        ins_pg = {"id": "c_pg", "name": "pixora-postgres", "running": True}
        controls = view._build_exec_terminal_view(ins_pg)
        assert len(controls) == 3  # [tab_strip, term_bar, term_box]
        assert view._exec_span_cur is not None
        assert view._exec_span_cur.text == "\u00a0"
        assert len(view._exec_tabs) == 1
        assert view._exec_tabs[0]["title"] == "pixora-postgres #1"

        # 在同一容器中新开第 2 个并行终端标签
        view._ensure_exec_pty_started("c_pg", container_name="pixora-postgres", force_new_tab=True)
        assert len(view._exec_tabs) == 2
        assert view._exec_tabs[1]["title"] == "pixora-postgres #2"

        # 切换到另一个容器新开终端，原容器的 2 个终端标签保持存活不销毁
        view._ensure_exec_pty_started("c_redis", container_name="pixora-redis")
        assert len(view._exec_tabs) == 3
        assert view._exec_cid == "c_redis"
        assert sum(1 for p in fake_ptys if p.close.called) == 0

        # 切回第 1 个标签（验证跨容器原地 0ms 切换与左栏/底栏收起展开）
        first_tab_id = view._exec_tabs[0]["id"]
        view._switch_exec_tab(first_tab_id)
        assert view._active_exec_tab_id == first_tab_id
        assert view._exec_cid == "c_pg"

        assert view.left_pane.visible is True
        view._toggle_left_sidebar()
        assert view.left_pane.visible is False
        assert view.expand_left_chip.visible is True
        view._toggle_left_sidebar()
        assert view.left_pane.visible is True

        assert view.log_panel.visible is True
        view._toggle_bottom_logs()
        assert view.log_panel.visible is False
        assert view.expand_logs_chip.visible is True
        view._toggle_bottom_logs()
        assert view.log_panel.visible is True

        # 关闭单个标签仅销毁对应 PTY
        view._close_exec_tab(first_tab_id)
        assert len(view._exec_tabs) == 2
        assert fake_ptys[0].close.call_count == 1
        assert fake_ptys[1].close.call_count == 0
        assert fake_ptys[2].close.call_count == 0

        # 停止 c_pg 容器仅关闭 c_pg 的标签，保留 c_redis 标签
        view._close_exec_tabs_for_container("c_pg")
        assert len(view._exec_tabs) == 1
        assert view._exec_tabs[0]["container_id"] == "c_redis"

        # 视图销毁关闭剩余全部标签
        view.cleanup()
        assert view._exec_tabs == []
        assert view._exec_pty is None
        assert fake_ptys[2].close.call_count == 1


def test_ssh_config_include_preview_and_selective_import(tmp_path: Path) -> None:
    ssh_dir = tmp_path / ".ssh"
    inc_dir = ssh_dir / "config.d"
    inc_dir.mkdir(parents=True)
    key_file = ssh_dir / "id_prod_ed25519"
    key_file.write_text("dummy", encoding="utf-8")

    (inc_dir / "prod.conf").write_text(
        f"Host prod-db\n"
        f"    HostName 10.20.30.40\n"
        f"    User postgres\n"
        f"    Port 2222\n"
        f"    IdentityFile \"{key_file}\"\n",
        encoding="utf-8",
    )
    main_cfg = ssh_dir / "config"
    main_cfg.write_text(
        "Include config.d/*.conf\n\n"
        "Host *\n"
        "    ServerAliveInterval 30\n\n"
        "Host bastion app-web\n"
        "    HostName=43.165.187.82\n"
        "    User root\n"
        "    ProxyJump jump.internal\n",
        encoding="utf-8",
    )

    svc = RemoteManagerService(store_path=tmp_path / "remote_hosts.dat")

    prev = svc.preview_ssh_config(main_cfg)
    names = [h["name"] for h in prev["hosts"]]
    assert names == ["prod-db", "bastion", "app-web"]
    assert prev["hosts"][0]["port"] == 2222
    assert prev["hosts"][0]["key_path"] == str(key_file)
    assert prev["hosts"][1]["proxy_jump"] == "jump.internal"

    # 仅勾选导入其中 2 台
    res1 = svc.import_ssh_config(main_cfg, selected_names={"prod-db", "app-web"})
    assert res1["imported"] == 2
    assert len(svc.list_hosts(protocol="ssh")) == 2

    # 修改端口后开启 overwrite 覆盖同步
    (inc_dir / "prod.conf").write_text(
        "Host prod-db\n    HostName 10.20.30.40\n    User postgres\n    Port 2200\n",
        encoding="utf-8",
    )
    res2 = svc.import_ssh_config(main_cfg, selected_names={"prod-db"}, overwrite=True)
    assert res2["updated"] == 1
    prod_host = next(h for h in svc.list_hosts(protocol="ssh") if h["name"] == "prod-db")
    assert prod_host["port"] == 2200

    # UI 视图包含可见导入按钮、真实弹窗挂载与关闭生命周期正常且无布局违规
    class _DialogProbePage:
        def __init__(self) -> None:
            self.overlay = []
            self.controls = []
            self.theme_mode = ft.ThemeMode.DARK
            self.window = MagicMock()
            self.window.width = 1200
            self.window.height = 800
            self.shown_dialogs = []

        def show_dialog(self, dlg) -> None:
            self.shown_dialogs.append(dlg)

        def pop_dialog(self) -> None:
            if self.shown_dialogs:
                self.shown_dialogs.pop()

        def update(self, *args) -> None:
            pass

        def run_task(self, *args, **kwargs) -> None:
            pass

    probe_page = _DialogProbePage()
    rview = RemoteManagerView(probe_page)
    assert _walk_layout_violations(rview) == []
    rview._open_import_ssh_config_dialog(main_cfg)
    assert len(probe_page.shown_dialogs) == 1
    assert _walk_layout_violations(probe_page.shown_dialogs[0]) == []
    rview.cleanup()


def test_resilient_translate_and_inplace_screenshot_overlay() -> None:
    # 1. 智能语种互译方向
    assert resolve_smart_target_lang("Universal TTS voice preset selector", "zh-Hans") == "zh-Hans"
    assert resolve_smart_target_lang("我们的快捷键翻译已经支持原位显示", "zh-Hans") == "en"
    assert resolve_smart_target_lang("おはようございます", "zh-Hans") == "zh-Hans"

    # 2. 主引擎异常时自动无缝回退备用引擎 + 批量单次合并翻译
    svc = TranslateService()
    with patch.object(svc, "_translate_via_bing_web", return_value=None), patch.object(
        svc, "_translate_via_google_gtx", return_value=("第一行译文\n第二行译文", "")
    ):
        batch_out = asyncio.run(svc.translate_batch(["First line", "Second line"], target_lang="zh-Hans"))
        assert batch_out == ["第一行译文", "第二行译文"]

    # 3. OCR 同行碎片框合并 + 原位背景采样涂抹与译文渲染
    orig = Image.new("RGB", (420, 90), (18, 22, 30))
    dr = ImageDraw.Draw(orig)
    dr.text((24, 32), "Universal TTS voice selector", fill=(240, 244, 250))

    ocr_raw = [
        ([[22, 28], [160, 28], [160, 58], [22, 58]], "Universal TTS", 0.98),
        ([[168, 28], [360, 28], [360, 58], [168, 58]], "voice selector", 0.97),
    ]
    blocks = merge_ocr_line_boxes(ocr_raw, 420, 90)
    assert len(blocks) == 1
    assert blocks[0]["src_text"] == "Universal TTS voice selector"
    blocks[0]["dst_text"] = "通用 TTS 语音预设选择器"

    rendered = render_inplace_translated_image(orig, blocks)
    assert rendered.size == orig.size
    # 原位区域像素已发生变化（抹除英文并绘入高对比中文字符）
    diff = np.abs(np.array(rendered, dtype=np.int16) - np.array(orig, dtype=np.int16))
    assert int(diff[24:64, 20:365].sum()) > 5000
