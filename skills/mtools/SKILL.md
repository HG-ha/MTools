---
name: mtools
description: >-
  Use MTools desktop MCP for local image/audio/video processing, ASR/TTS,
  OCR, subtitle workflows, and developer utilities. Prefer when the user asks
  to compress/convert media, generate subtitles, remove watermarks, OCR images,
  translate text, or call local HTTP/WebSocket tools. Requires MTools app
  running with MCP enabled (default http://127.0.0.1:8765/mcp).
version: 1.0.0
license: MIT
platforms: [windows, macos, linux]
metadata:
  openclaw:
    emoji: "🧰"
    requires:
      config: ["mcp"]
  hermes:
    tags: [MTools, MCP, Media, Image, Video, Audio, Subtitle, OCR, Local]
---

# MTools MCP

MTools is a local desktop toolbox. Its **built-in MCP server** exposes 157 tools
(plus helpers). This skill teaches when and how to call them.

## Prerequisites

1. User has **MTools desktop app running**
2. Settings → **MCP 服务** → enabled
3. Default endpoint: `http://127.0.0.1:8765/mcp`
4. AI/ONNX features need models already downloaded inside MTools GUI

If MCP is offline: tell the user to open MTools and enable MCP. Do not invent paths.

## Call rules (strict)

1. Prefer **atomic tools**: `mtools_image_compress`, `mtools_video_convert`, …
2. Unknown params → `mtools_help("image.compress")` first
3. List capabilities → `mtools_tool_ids()` or `mtools_help()`
4. Fallback entry → `mtools_run(tool_id, params_json)`
5. Paths must be **absolute local paths** on the user's machine
6. Responses are JSON strings — check `ok` before continuing
7. Markdown viewer is **not** exposed via MCP

## Quick map (user intent → tool)

| User says | Call |
|-----------|------|
| 压缩图片 | `mtools_image_compress` |
| 图片转 jpg/png/webp | `mtools_image_format` |
| 抠图 / 去背景 | `mtools_image_background` |
| 深度估计 | `mtools_image_depth`（图片、GIF/动态 WebP/APNG 或视频；`model_key`: dav2_vits / dav2_vits_indoor / dav2_vits_outdoor） |
| OCR / 识字 | `mtools_image_ocr` |
| 去图片水印 | `mtools_image_watermark_remove` |
| 压缩视频 | `mtools_video_compress` |
| 视频转格式 | `mtools_video_convert` |
| 视频提取音频 | `mtools_video_extract_audio` |
| 视频去字幕 | `mtools_video_subtitle_remove` |
| 视频生成字幕 | `mtools_video_subtitle`（可 `target_lang`/`bilingual`/`burn_in`） |
| TS 分片合并 | `mtools_video_ts_merge` |
| 音频转文字 | `mtools_audio_to_text` |
| 文字转语音 | `mtools_audio_text_to_speech`（支持 `tts_engine="edge"` 微软在线语音） |
| 音频剪辑/响度 | `mtools_audio_edit` |
| 静音切除 | `mtools_video_silence_remove` |
| 视频裁剪/合并 | `mtools_video_trim_merge` |
| 视频转动图/抽帧 | `mtools_video_to_gif` |
| 媒体信息探测 | `mtools_video_media_info` |
| 人脸打码 | `mtools_image_face_blur` |
| 二维码识别 | `mtools_image_qrcode_decode` |
| 文档扫描矫正 | `mtools_image_doc_scan` |
| App 图标生成 | `mtools_image_app_icon` |
| 截图美化 | `mtools_image_screenshot_beautify` |
| 相似图片查重 | `mtools_image_dedup` |
| PDF 工具箱 | `mtools_others_pdf_tool` |
| Word 文档工具 | `mtools_others_docx_tool` |
| 批量文件重命名 | `mtools_others_batch_rename` |
| 文件哈希与查重 | `mtools_others_file_hash` |
| 工具流水线 | `mtools_others_workflow` |
| SSL/TLS 证书 | `mtools_dev_ssl_cert` |
| IP/CIDR 子网 | `mtools_dev_subnet_calc` |
| JSON 转代码 | `mtools_dev_json_to_code` |
| cURL 转代码 | `mtools_dev_curl_convert` |
| JSON 查询/对比/Schema | `mtools_dev_json_query_diff` |
| CSV/表格转换 | `mtools_dev_csv_tool` |
| URL 解析与构造 | `mtools_dev_url_parser` |
| 进制/位运算/字节 | `mtools_dev_radix_calc` |
| SSH/RSA 密钥/签名 | `mtools_dev_keygen` |
| 文本批处理/命名转换 | `mtools_dev_text_process` |
| .env/Properties 工具 | `mtools_dev_env_tool` |
| Mock 数据生成 | `mtools_dev_mock_data` |
| chmod/HTTP/MIME/正则速查 | `mtools_dev_chmod_cheatsheet` |
| 本机端口占用与进程 | `mtools_dev_port_process` |
| 目录树与代码统计 | `mtools_others_project_stats` |
| SVG 压缩与 Data URI | `mtools_others_svg_tool` |
| 数据库管理 (MySQL/PostgreSQL/SQLite) | `mtools_dev_sqlite_viewer` |
| Redis 管理 (SCAN/键值/监控) | `mtools_dev_redis_manager` |
| 局域网静态服务器 | `mtools_dev_local_server` |
| Webhook 抓包器 | `mtools_dev_webhook_inspector` |
| HTTP 并发压测 | `mtools_dev_http_bench` |
| 2FA / TOTP 验证码 | `mtools_dev_totp_tool` |
| Docker Run ↔ Compose | `mtools_dev_docker_convert` |
| Nginx/.gitignore 生成 | `mtools_dev_config_gen` |
| ID 生成与反解 | `mtools_dev_id_inspector` |
| Unicode/隐形字符清理 | `mtools_dev_unicode_inspector` |
| 日志分析与过滤 | `mtools_dev_log_analyzer` |
| HTML/CSS/JS 与 CSS 生成 | `mtools_dev_web_css_tool` |
| 图片差异对比 | `mtools_image_diff` |
| 主色调与色卡 | `mtools_image_palette` |
| 图片滤镜调色 | `mtools_image_filter` |
| 频域隐形盲水印 | `mtools_image_blind_watermark` |
| 社媒裁剪/条形码/字符画 | `mtools_image_social_ascii` |
| 音频降噪/声道/波形图 | `mtools_audio_effects` |
| 字幕偏移/双语/清洗 | `mtools_video_subtitle_tool` |
| 视频去黑边/旋转/翻转 | `mtools_video_transform` |
| 视频 BGM 混音 | `mtools_video_bgm_mix` |
| 压缩包预览/乱码修复 | `mtools_others_archive_tool` |
| 目录对比与同步 | `mtools_others_dir_sync` |
| 磁盘空间占用分析 | `mtools_others_disk_analyzer` |
| 文件 AES-GCM 加密 | `mtools_others_file_encrypt` |
| 敏感信息脱敏 | `mtools_others_pii_redact` |
| 代码片段收藏夹 | `mtools_others_snippet_vault` |
| 单位换算与数学计算 | `mtools_others_unit_calc` |
| LLM Token/RAG/Prompt | `mtools_dev_llm_token` |
| 本地反向代理抓包 | `mtools_dev_reverse_proxy` |
| OpenAPI 解析/Mock/代码生成 | `mtools_dev_openapi_mock` |
| HTTP 耗时瀑布/安全头/死链巡检 | `mtools_dev_http_probe` |
| Hex 查看/Magic Bytes/结构解码 | `mtools_dev_hex_inspector` |
| Git 提交统计/Changelog/Patch | `mtools_dev_git_changelog` |
| Mermaid 图表/万能表格/HTML 转 MD | `mtools_dev_mermaid_table` |
| 远程连接管理 (SSH/RDP/VNC/隧道) | `mtools_dev_remote_manager` |
| 多云 DNS 管理 (CF/阿里/腾讯/华为/Porkbun) | `mtools_dev_cloud_dns` |
| 电影台词长图拼接/长图切分 | `mtools_image_subtitle_long` |
| CSS 雪碧图合图与切分 | `mtools_image_sprite_sheet` |
| EXIF 时间批改与 GPS 坐标转换 | `mtools_image_exif_gps` |
| WCAG 对比度与 4K 渐变壁纸 | `mtools_image_wcag_wallpaper` |
| 音频定长/CUE/静音分段 | `mtools_audio_split_track` |
| 视频缩略图预览卡 | `mtools_video_contact_sheet` |
| 视频分屏/画中画/绿幕抠像 | `mtools_video_compose_fx` |
| 剪贴板历史与智能路由 | `mtools_others_clipboard_history` |
| 文件夹监控自动流水线 | `mtools_others_folder_watcher` |
| 本地全文搜索与批量替换(含PDF/Word) | `mtools_others_fulltext_search` |
| 表格聚合与离线 PNG 图表 | `mtools_others_data_chart` |
| Shamir 密钥分片与密码审计 | `mtools_others_shamir_secret` |
| Hosts 校验/世界会议时区/工作日 | `mtools_others_hosts_timezone` |
| 局域网双向快传与共享剪贴板 | `mtools_others_lan_transfer` |
| Excel (.xlsx) 多表预览/互转/合并拆分 | `mtools_others_excel_tool` |
| MTR 路由追踪与丢包诊断 | `mtools_dev_mtr_tool` |
| GitHub 加速与本地代理 | `mtools_dev_github_accel` |
| Docker 容器/镜像/日志管控 | `mtools_dev_docker_panel` |
| 端口与进程实时清理 | `mtools_dev_port_process` |
| MQTT 实时调试客户端 | `mtools_dev_mqtt_client` |
| MCP 服务调试器 | `mtools_dev_mcp_inspector` |
| 系统硬件与进程监控 | `mtools_others_system_monitor` |
| PPTX 生成解析与 EPUB 阅读提取 | `mtools_others_pptx_epub` |
| 人声分离 | `mtools_audio_vocal_extraction` / `mtools_video_vocal_separation` |
| 字幕格式互转 | `mtools_subtitle_convert` |
| AI 润色字幕 | `mtools_ai_subtitle_fix` |
| 翻译 | `mtools_others_translate` |
| 证件照 | `mtools_others_id_photo` |
| HTTP 请求 | `mtools_dev_http_client` |
| WebSocket | `mtools_websocket`（connect→send→receive→disconnect） |
| 录屏 | 仅 GUI，MCP 不可用 |

Naming: `tool_id` `image.compress` → atomic tool `mtools_image_compress`
(`mtools_` + dots → underscores).

## Workflows

### A. Compress a photo

```
mtools_image_compress(
  input_path="C:/photos/a.jpg",
  quality="high",          # high|medium|low
  compress_mode_name="balanced"  # fast|balanced|max
)
```

### B. Video → subtitles (timestamps / translate / burn-in)

```
mtools_video_subtitle(
  input_path="C:/a.mp4",
  language="zh",
  target_lang="en",   # optional translate
  bilingual=True,     # original + translation
  burn_in=False       # True = burn into video
)
```

Then optionally preserve timing with AI fix:

```
mtools_ai_subtitle_fix(
  segments_json='[{"text":"...","start":0,"end":1.2}, ...]',
  base_url=..., api_key=..., model=...
)
```

Need SenseVoice/Whisper model downloaded in MTools first.

### C. Audio → text

```
mtools_audio_to_text(input_path="C:/a.mp3", language="zh")
```

Default engine is SenseVoice (50+ languages) via sherpa-onnx.

### D. Remove hardsubs / watermarks

Prefer exact region:

```
mtools_video_subtitle_remove(
  input_path="C:/a.mp4",
  left=0, top=800, right=1920, bottom=1080
)
```

Or band: `subtitle_region="bottom"|"top"`. Needs subtitle-remove model in MTools.

### E. Compress video with controls

```
mtools_video_compress(input_path="C:/a.mp4", scale="720p", crf=23, fps=30)
```

### F. WebSocket session

```
1. mtools_websocket(action="connect", url="ws://127.0.0.1:8080")
   → save session_id
2. mtools_websocket(action="send", session_id=..., message="ping")
3. mtools_websocket(action="receive", session_id=...)
4. mtools_websocket(action="disconnect", session_id=...)
```

## Error handling

| Symptom | What to do |
|---------|------------|
| connection refused | Ask user to start MTools + enable MCP |
| `ok: false` + 模型未下载 | Ask user to download model in MTools GUI |
| path not found | Ask for a real absolute path |
| ffmpeg unavailable | Ask user to configure FFmpeg in MTools settings |

## Do / Don't

- **Do** call `mtools_status` once when unsure if MCP is healthy
- **Do** keep `output_path` empty when auto output is fine
- **Don't** expose or log API keys from `mtools_ai_subtitle_fix`
- **Don't** claim screen recording works over MCP
- **Don't** call fat legacy tools (`mtools_image` with action=…) — use atomics

## Install MCP client config

See [install.md](install.md) for OpenClaw / Hermes / Cursor snippets.
