# MTools 内置 MCP

MTools 桌面应用可在本地暴露 **Streamable HTTP MCP**，供 OpenClaw、Hermes、Cursor 等 Agent 调用桌面工具。当前版本的工具目录以 `mtools_tool_ids` 返回的列表为准。

## 桌面 Agent 与模型接口

在 **本地模型 → MCP 工具 → 内置对话工具** 中选择「智能选择」「仅对话」或「始终提供工具」。这里的设置只影响桌面聊天。内置工具在进程内调用，不需要打开下方的 MCP 服务开关。

例如，上传一张图片后发送「先等比缩放到宽度 160 像素，然后转成 WebP」。聊天中可以查看计划、每一步的结果和实际生成的文件。接着说「把上一步的结果转成 JPG」，Agent 可以引用同一对话中最近生成的文件。多个候选文件容易混淆时，请说明使用哪个文件。

| 调用入口 | 行为 |
|---|---|
| 桌面聊天 | 按选择的模式提供工具。模型按需检索和执行，涉及授权的步骤会在对话中请求确认。 |
| OpenAI 兼容接口 | 按调用方的请求转发到推理后端。调用方提供的 `tools` 和模型返回的工具调用由调用方处理。 |
| Ollama 兼容接口 | 只转换协议字段和流式数据格式，保留调用方的消息和显式采样选项。 |
| MCP 的 `mtools_local_ai(action="chat")` | 直连模型。旧参数 `enable_agent`、`web_search` 保留兼容，但不再触发工具或联网。 |

以上三个对外模型入口均不添加桌面对话的系统提示词、历史、内置工具或思考预算。调用方如需编排工作流，可自行选择下方 MCP 工具，并将结果传给模型。

## 启用

1. 打开 MTools → **设置 → MCP 服务**
2. 打开开关，可选修改端口（默认 `8765`）
3. 复制连接地址或「Cursor 配置」

默认端点：

```text
http://127.0.0.1:8765/mcp
```

服务随 MTools 进程启停；关闭应用即停止 MCP。

## Agent Skills

面向 OpenClaw / Hermes 的用法说明在仓库：

```text
skills/mtools/SKILL.md      # Agent 调用规范与工作流
skills/mtools/install.md    # 各平台接入配置
```

安装 Skill 后，Agent 会优先使用原子工具（如 `mtools_image_compress`），并在不确定时先调 `mtools_help`。

## 工具面

| 类型 | 说明 |
|------|------|
| 原子工具 | `mtools_<category>_<action>`，每工具仅含该场景参数 |
| `mtools_help` / `mtools_tool_ids` | 查参数与能力列表 |
| `mtools_run` | 统一入口：`tool_id` + `params_json` |
| `mtools_websocket` | WebSocket 完整生命周期 |
| `mtools_subtitle_convert` / `mtools_ai_subtitle_fix` | 字幕独立工具 |
| `mtools_local_ai` | 全模态本地大模型工作台（市场检索、下载/续传、模型参数自省、对话/识图/绘画/视频/语音/音乐生成与 API 网关控制） |

推荐调用顺序：

```text
mtools_status → mtools_help(tool_id) → 原子工具
```

## 限制

- 文件路径必须是本机绝对路径
- AI/ONNX 功能需用户先在 GUI 下载模型
- `video.screen_record` 仅 GUI，MCP 不可用
- 部分能力相对 GUI 为简化实现（复杂可视化裁剪、完整增强管线等）

## 开发说明

实现位于 `src/mcp_server/`，生命周期由 `src/services/mcp_server_service.py` 管理。
