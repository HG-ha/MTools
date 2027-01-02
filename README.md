> **其他项目推荐 · [ArgusAI](https://github.com/HG-ha/Argusai)**
>
> 跨平台的 Agent 原生安全工作台，支持自主 Agent、多智能体协作、实时流量分析与全平台逆向，可由 Claude Code、Codex、Cursor 等本地 Agent 驱动。
>
> **创作工具推荐 · [FilmOS Studio](https://app.filmos.com/)**
>
> 面向影视与短视频创作者的 AI / Agent 驱动模块化制作工作台，提供无限画布、脚本分镜、素材生成与 3D 预演一体化流水线（支持桌面端与 Web 端，含 MCP 集成）。专属邀请码：4FZW4HRB，注册即获得500积分

---

<div align="center">

<img src="./src/assets/icon.png" alt="MTools Logo" width="128" height="128">

# MTools
一款**全能、离线优先、Agent 友好、支持本地 GPU 加速**的跨平台开源桌面工具箱

[![Python](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)
[![Flet](https://img.shields.io/badge/Flet-1.0.5-brightgreen.svg)](https://flet.dev/)
[![Tools](https://img.shields.io/badge/Tools-160%2B-blueviolet.svg)](https://github.com/HG-ha/MTools)
[![MCP](https://img.shields.io/badge/MCP-Agent%20Friendly-008080.svg)](./docs/mcp.md)
[![License](https://img.shields.io/badge/License-MIT-orange.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg)]()
[![Downloads](https://img.shields.io/github/downloads/HG-ha/MTools/total?style=flat-square)](https://github.com/HG-ha/MTools/releases)
[![QQ Channel](https://img.shields.io/badge/QQ%20Channel-Join-12B7F5?style=flat-square)](https://pd.qq.com/s/gr99cpb7i7)

**[下载安装包](https://github.com/HG-ha/MTools/releases)** · **[加入 QQ 频道（公告 / 问答）](https://pd.qq.com/s/gr99cpb7i7)** · **[QQ 交流群 1029212047](https://qm.qq.com/q/gHf7f0R3zy)**

</div>

## MTools 是什么？

**MTools** 是一个装在一个软件里的「**个人全能桌面工作站**」，把日常工作中最常反复找在线网站、装一堆零碎小软件的功能全部集成到本地：

- **告别广告网站与隐私上传**：内置 **160+ 项**图片处理、音视频剪辑与超分/插帧、OCR 识别、PDF/Office 文档、开发调试与系统效率工具，**所有文件与数据默认完全在本机处理**，开箱即用、免费开源。
- **开箱即用的全模态本地 AI**：无需折腾 Python / PyTorch 环境，直接在桌面本地运行大模型对话、多模态看图识字、AI 绘画、AI 视频、离线语音转文字/配音克隆与 AI 音乐，自动调用 NVIDIA CUDA / DirectML / Apple Metal 硬件加速。
- **随呼随用的系统级效率工具**：常驻后台提供全局快捷键呼出的**剪贴板历史浮窗（文字+图片+自动粘贴）**、**随手记事本浮窗**与**定时提醒**；同时内置涵盖 **SSH / FTP / VNC / RDP / IPMI(BMC) / 串口通信 / Docker** 的多标签远程连接与终端工具。
- **为 AI Agent 与开发者而生**：一键把本机已安装的模型暴露为 **OpenAI & Ollama 双协议本地 API**，并通过内置 **MCP 服务**让 Claude Code、Cursor、OpenClaw 等 Agent 直接调用全部 160+ 项桌面工具。

---

## 合作伙伴

<div align="center">
<a href="https://www.dkdun.cn/aff/ELKWZECA">
<picture>
<source media="(prefers-color-scheme: dark)" srcset="./assets/dkdun_logo_white.png">
<source media="(prefers-color-scheme: light)" srcset="./assets/dkdun_logo.png">
<img src="./assets/dkdun_logo.png" alt="林枫云" height="44">
</picture>
</a><br>
<b><a href="https://www.dkdun.cn/aff/ELKWZECA">林枫云 www.dkdun.cn</a></b> — 提供稳定的云服务器资源，支持本项目运行
</div>

<div align="center">
<table>
<tr>
<td align="center" width="50%">
<a href="https://www.atlascloud.ai/">
<picture>
<source media="(prefers-color-scheme: dark)" srcset="./assets/atlas_cloud_logo_white.svg">
<source media="(prefers-color-scheme: light)" srcset="./assets/atlas_cloud_logo.svg">
<img src="./assets/atlas_cloud_logo.svg" alt="Atlas Cloud" width="120">
</picture>
</a><br>
<sub><b><a href="https://www.atlascloud.ai/">Atlas Cloud</a></b> · 一个 API 接入 300+ 大模型（<code>https://api.atlascloud.ai/v1</code>）· <a href="./docs/ai_providers.md">配置说明</a></sub>
</td>
<td align="center" width="50%">
<a href="https://dmc.cc/">
<img src="./assets/dmc_logo.png" alt="DMC" height="28">
</a><br>
<sub><b><a href="https://dmc.cc/">DMC dmc.cc</a></b> · 国产开源大模型 API，OpenAI 兼容，适用于字幕修复与 AI 翻译</sub>
</td>
</tr>
</table>
<sub>
<b><a href="https://sub2api.chenhaibot.com/">辰亥聚合 API</a></b> — AI API 中转服务 · <b><a href="https://batianai.cc/">霸天 AI</a></b> — 多模型 API 中转服务
</sub>
</div>

---

## 界面预览

<div align="center">
<table>
<tr>
<td align="center">
<img src="./assets/MTools_Light.png" alt="Light Mode" width="400">
<br><b>浅色主题</b>
</td>
<td align="center">
<img src="./assets/MTools_Dark.png" alt="Dark Mode" width="400">
<br><b>深色主题</b>
</td>
</tr>
</table>
</div>

---

## 核心功能概览

| 模块 | 核心定位 | 代表能力 |
|------|---------|---------|
| **本地模型工作台** | 离线全模态 AI + 内置 Agent，免配 Python 环境，GPU 自动加速 | 文本对话与思考、视觉 OCR、AI 绘画（FLUX / Z-Image / SD）、AI 视频、语音合成与克隆、AI 音乐、SVG 生成、ModelScope / HF 双源市场 |
| **系统级效率浮窗** | 后台常驻 + 跨平台全局快捷键随呼随用 | 剪贴板历史（文字 / 图片 / 自动粘贴）、随手记事本浮窗、定时提醒与桌面通知、全局截图 OCR 与翻译 |
| **远程连接与终端** | 软件内多标签直连，零外部依赖覆盖主流协议 | SSH 终端、FTP / FTPS、VNC、RDP、IPMI / Redfish BMC（电源 / 传感 / SEL / SOL）、串口通信（终端 + HEX 监视）、Docker 面板、本地 FTP / TFTP 服务 |
| **图片处理（35+）** | AI 增强与批量编辑全部本地完成 | Real-ESRGAN / Anime4K 超分、智能抠图、AI 证件照、去水印（含 GIF）、PP-OCRv5、压缩 / 裁剪 / 格式互转、截图美化、二维码与 EXIF |
| **音视频媒体（35+）** | 流式 GPU 加速与双语字幕全流程 | 视频超分、RIFE 插帧、AI 去字幕 / 水印、SenseVoice / Whisper 语音转字幕、离线 / Edge TTS、人声分离、剪辑压缩转 GIF、跨平台录屏 |
| **开发与办公（85+）** | 一站式开发调试、文档转换与自动化流水线 | Redis / MySQL / PG / SQLite、多云 DNS、GitHub 加速、GB 级流式日志、HTTP / WS / MQTT / MTR、PDF / Word / Excel / PPTX、可视化流水线与目录监控 |

<details>
<summary>展开查看完整功能清单（160+ 项，支持「卡片网格 / 紧凑列表」一键切换）</summary>

#### 本地模型（Local AI Studio）
- **七大离线模态**：原生驱动 `llama.cpp` 与 `stable-diffusion.cpp`，本地运行对话/思考、视觉多模态（看图/视频/文档 OCR）、文生图、文生视频、语音合成与零样本声音克隆、AI 音乐及 SVG 生成。
- **内置 Agent 与沙箱**：模型可直接检索并调用 MTools 160+ 桌面工具与外部 MCP 服务，提供会话文件沙箱与操作前确认机制。
- **长对话管理**：桌面聊天会按 token 预算保留最近问答，在接近窗口上限时用本机模型整理较早的内容。输入 `/context` 查看用量、摘要和会话固定要求，`/compact` 手动压缩，或输入 `/compact 保留接口约定和待办` 指定重点。原始聊天保留，可恢复。详情见[上下文管理](docs/chat-context.md)。
- **双源市场与硬件适配**：聚合 ModelScope / HuggingFace，按显存与内存自动评估流畅度；支持 GGUF 头动态解析、多卷与 PLE 合并、独立 DiT 编码器/VAE 自动配对、断点续传与一键绑定为全局翻译/字幕 AI。

#### 图片处理（35+ 项）
- **AI 视觉**：Real-ESRGAN / Anime4K 超分、智能抠图换背景、AI 证件照、图片/GIF 去水印、PP-OCRv5 离线识别、人脸自动打码、单目深度图估计。
- **编辑与批量工具**：无损/有损压缩、格式互转、尺寸调整、自由裁剪、旋转翻转、边框、平铺/盲水印、截图美化、文档扫描矫正、EXIF/GPS 坐标转换、相似图查重、图像对比、滤镜调色、色板提取、二维码生成/解码、App 图标、雪碧图与台词拼图。

#### 音视频媒体（35+ 项）
- **AI 视频与音频**：流式视频超分、RIFE 帧率插帧、AI 去字幕/水印、SenseVoice / Whisper 转文字（导出 SRT / VTT / LRC）、双语字幕压制（16:9 实时预览与术语表）、人声与伴奏分离、本地离线 / Edge TTS。
- **剪辑与录制**：压缩、格式转换、剪辑合并、旋转缩放、倍速、转 GIF、关键帧与接触表、音视频混流、特效防抖、TS 分片合并、音频去静音/音效、跨平台屏幕录制（Windows GDI / macOS AVFoundation / Linux X11 & Wayland）。

#### 开发与运维（60+ 项）
- **远程与硬件连接**：SSH 交互终端 + 远程文件管理、FTP/FTPS、VNC、RDP、IPMI 2.0 / Redfish BMC 带外管理（含 SOL 串口）、跨平台串口调试（VT100 终端 + HEX 收发/DTR/RTS/定时发送）。
- **服务与数据运维**：Docker 容器管理与交互 Shell、本地常驻 FTP/TFTP 服务端、Redis / MySQL / PostgreSQL / SQLite 客户端、多云 DNS、常驻后台 GitHub 加速、GB 级大文件流式日志分析、MCP 调试器。
- **网络与编码辅助**：HTTP 调试与压测、WebSocket、OpenAPI Mock、反向代理与静态服务、Webhook 捕获、HAR 分析、MQTT、MTR 路由追踪、端口扫描与进程管理、SSL 证书检测、子网计算、JSON/YAML/TOML/XML/CSV/SQL 互转、cURL 转代码、正则、Diff、JWT/TOTP/Hash/Cron/时间戳。

#### 办公文档与效率自动化（28+ 项）
- **效率浮窗与自动化**：全局剪贴板历史（文字/图片/自动粘贴）、随手记事本浮窗、定时提醒与桌面通知、可视化「工具流水线」与「目录监控」、代码片段收藏夹、局域网扫码快传。
- **文档与文件工具**：PDF 工具箱（合并/拆分/压缩/提取/转图/水印/加密）、Word / Excel / PPTX / EPUB 处理、数据聚合与统计图表、多引擎文本翻译、全文检索与批量替换、目录同步、磁盘占用分析、批量正则重命名、文件加密、敏感信息脱敏、Shamir 密钥分片、Hosts 与时区对齐、代码统计、系统监控。

</details>

---

## 本地开放 API 网关与 MCP / Agent 接入

### 1. OpenAI & Ollama 双协议本地开放 API 网关
MTools 可将已安装的本地模型一键暴露为标准 HTTP 服务（默认地址 `http://127.0.0.1:11435`），供 Cursor、Claude Code、Cherry Studio、Open WebUI、Dify、沉浸式翻译或任意 SDK 直接调用：
- **启用方式**：打开 MTools → **本地模型 → 服务设置** → 开启「本地开放 API 服务」（支持本机或局域网监听、可选 API Key 鉴权、开机/启动自启与按需自动唤醒/空闲释放模型）。
- **内置离线交互式文档**：浏览器访问 `http://127.0.0.1:11435/docs`（及 `/openapi.json`）即可查看当前已安装各模型基于 GGUF 头动态自省出的完整支持参数与调用示例。
- **全模态端点覆盖**：
  - OpenAI 兼容：`GET /v1/models`、`GET /v1/models/{id}`、`POST /v1/chat/completions`、`POST /v1/embeddings`、`POST /v1/images/generations`、`POST /v1/videos/generations`、`POST /v1/audio/speech`、`POST /v1/audio/music`
  - Ollama 兼容：`GET /api/tags`、`GET /api/ps`、`POST /api/show`、`POST /api/chat`、`POST /api/generate`

### 2. Streamable HTTP MCP 服务
MTools 内置 **Streamable HTTP MCP**，开启后可供 Claude Code、Cursor、OpenClaw、Hermes 等外部 Agent 直接调用 160+ 项桌面工具能力及 `mtools_local_ai` 本地大模型推理能力：

1. 打开 MTools → **设置 → MCP 服务** → 启用（也可在系统托盘一键开关）
2. 默认端点：`http://127.0.0.1:8765/mcp`
3. 将仓库内 Skill 安装到 Agent：[`skills/mtools/`](./skills/mtools/)
4. 详细接入配置与工具说明见 [`skills/mtools/install.md`](./skills/mtools/install.md) 与 [`docs/mcp.md`](./docs/mcp.md)

---

## 快速开始

### 方式一：下载发布版（推荐）

直接下载已编译好的独立安装包/压缩包，**无需安装 Python**：

- **[GitHub Releases 下载](https://github.com/HG-ha/MTools/releases)**
- **[国内高速镜像下载](https://openlist.wer.plus/MTools)**

预编译版本选择说明：
- **Windows 10/11 (x64)**
  - `MTools_Windows_amd64`：标准版，体积最小，内置 DirectML 通用显卡加速（支持 NVIDIA / AMD / Intel 显卡），开箱即用；显存低于 8 GB 或早于 RTX 30 系的设备优先推荐此版本。
  - `MTools_Windows_amd64_CUDA`：精简 CUDA 版，体积中等，ONNX 视觉/语音工具使用 CUDA 加速，需本机已安装 CUDA 12.x + cuDNN 9.x。
  - `MTools_Windows_amd64_CUDA_FULL`：完整 CUDA 版，内置完整 CUDA 与 cuDNN 运行库，无需手动配置环境（NVIDIA 独显及 Tesla TCC 计算卡推荐）。
- **macOS (Apple Silicon / arm64)**
  - `MTools_Darwin_arm64`：支持 M1 / M2 / M3 / M4 等 Apple Silicon 芯片；本地大模型与 AI 绘画默认启用 **Apple Metal GPU** 硬件加速，图像/视频超分与插帧支持 **CoreML Metal** 加速。
  - 若 macOS 首次打开提示“已损坏，无法打开”，将应用拖入 `/Applications` 后在终端执行一次放行命令即可：
    ```bash
    sudo xattr -cr /Applications/MTools.app
    ```
- **Linux (x64)**
  - `MTools_Linux_amd64`：标准版，体积最小（ONNX 工具使用 CPU；本地大模型工作台仍可按需下载 Vulkan / CUDA 扩展引擎加速）。
  - `MTools_Linux_amd64_CUDA`：精简 CUDA 版，需系统已配置 CUDA 12.x + cuDNN 9.x。
  - `MTools_Linux_amd64_CUDA_FULL`：完整 CUDA 版，内置完整 CUDA 与 cuDNN 运行库，开箱即用。

### 方式二：从源码运行

#### 环境要求
- **操作系统**：Windows 10/11、macOS 或 Linux
- **Python**：3.12
- **包管理器**：[uv](https://github.com/astral-sh/uv)（推荐）

#### 安装与启动

```bash
# 1. 克隆仓库
git clone https://github.com/HG-ha/MTools.git
cd MTools

# 2. 一键同步依赖（自动创建 .venv 虚拟环境）
uv sync

# 3. 启动桌面端
uv run flet run
```

在 Windows / Linux 源码环境下切换 ONNX Runtime 为原生 NVIDIA CUDA 加速（可选）：

```bash
uv remove onnxruntime-directml onnxruntime
uv add onnxruntime-gpu==1.24.4
# 若本机未安装 CUDA 12 / cuDNN 9，可改用内置运行库依赖（体积较大）：
# uv add "onnxruntime-gpu[cuda,cudnn]==1.24.4"
```

> 如需自行打包编译各平台独立安装包，请参考 **[完整编译指南](./docs/build_guide.md)**。

---

## 硬件加速架构

MTools 采用「**专用视觉/语音推理（ONNX Runtime + sherpa-onnx）**」与「**全模态生成式引擎（llama.cpp + stable-diffusion.cpp 按需扩展）**」双轨本地加速架构：

| 平台 | ONNX 视觉与语音工具默认后端 | 本地大模型与 AI 生图/生视频/音频引擎 | 说明 |
|------|---------------------------|-----------------------------------|------|
| **Windows** | `onnxruntime-directml` (DirectML) / 可选 `CUDA` | NVIDIA CUDA / Vulkan / AVX2 CPU | 标准版通吃 N/A/I 三家显卡；`CUDA_FULL` 版免配环境释放 NVIDIA 峰值算力并支持显存上限控制 |
| **macOS (Apple Silicon)** | `onnxruntime` + 静态分块 **CoreML Metal** | **Apple Metal GPU** 统一内存原生加速 | 充分利用 Apple Silicon 统一内存运行大参数 GGUF 与扩散模型 |
| **Linux (x64)** | `onnxruntime` (CPU) / 可选 `CUDA` | NVIDIA CUDA / Vulkan / CPU | 原生兼容 X11 与 Wayland（屏幕录制支持 `wf-recorder` / `slurp`） |

> 注：语音识别通过 **sherpa-onnx** 原生集成 SenseVoice / Whisper / Paraformer（完全本地离线，无需安装庞大的 PyTorch / `funasr` Python 依赖）。

---

## 致谢

### 开源项目参考

本项目在开发过程中参考或集成了以下优秀的开源项目：

- **[llama.cpp](https://github.com/ggml-org/llama.cpp)** - 高性能跨平台 LLM / VLM / 多模态 GGUF 推理引擎
- **[stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp)** - 纯 C/C++ 高性能扩散模型（FLUX / SD / Z-Image / 视频生成）推理引擎
- **[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)** - 高性能离线语音识别、VAD 与语音合成框架
- **[PPOCR_v5](https://github.com/Nnow2024/PPOCR_v5)** - 高精度离线 OCR 识别引擎
- **[FunASR](https://github.com/modelscope/FunASR)** - SenseVoice 等语音识别模型生态
- **[HivisionIDPhotos](https://github.com/Zeyi-Lin/HivisionIDPhotos)** - AI 证件照制作算法参考
- **[video-subtitle-remover](https://github.com/YaoFANGUK/video-subtitle-remover)** - 视频字幕与水印修复模型参考
- **[ICP_Query](https://github.com/HG-ha/ICP_Query)** - ICP 备案查询功能实现

### 外部服务

- **[ModelScope](https://www.modelscope.cn/)** & **[Hugging Face](https://huggingface.co/)** - 模型权重托管与检索平台
- **[imagetourl.net](https://imagetourl.net/)** - 图片转 URL 服务
- **[catbox.moe](https://catbox.moe/)** - 文件分享上传服务
- **[gh-proxy.com](https://gh-proxy.com/)** - GitHub 资源加速代理

### 合作伙伴 / 赞助

感谢以下合作伙伴对本项目的支持：

- **[Atlas Cloud](https://www.atlascloud.ai/)** - 提供 AI API 赞助支持，OpenAI 兼容的多模态推理平台，一个 API 接入 300+ 模型
- **[林枫云 www.dkdun.cn](https://www.dkdun.cn/aff/ELKWZECA)** - 提供稳定的云服务器资源
- **[DMC dmc.cc](https://dmc.cc/)** - 国产开源大模型 API，OpenAI 兼容
- **[辰亥聚合 API](https://sub2api.chenhaibot.com/)** - AI API 中转服务
- **[霸天 AI](https://batianai.cc/)** - 多模型 API 中转服务

> 外部云端 AI 服务商接入说明见 **[AI API 服务商指南](./docs/ai_providers.md)**

---

<div align="center">

## Star History

[![Star History Chart](https://star-history.dera.page/svg?repos=HG-ha/MTools&type=Date)](https://star-history.dera.page/#HG-ha/MTools&type=Date)

---

## 支持项目

如果这个项目对你有帮助，欢迎通过以下方式支持：

- 给项目点亮一个 Star
- 分享给更多需要的人
- 提交 Issue 和 Pull Request

---

**Made with Python & Flet**

**作者**：[HG-ha](https://github.com/HG-ha) · [加入 QQ 频道](https://pd.qq.com/s/gr99cpb7i7) · [加入 QQ 交流群 1029212047](https://qm.qq.com/q/gHf7f0R3zy)

**如果这个项目对你有帮助，欢迎点亮右上角 Star 支持！**

</div>
