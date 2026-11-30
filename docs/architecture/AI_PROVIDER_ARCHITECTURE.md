# AI Provider 与 Agent 架构

> 相关：`docs/architecture/DEEPSEEK_CHAT_INTEGRATION.md`、`docs/security/CREDENTIAL_SECURITY.md`

## 1. 分层

```
interface  /assistant（官方 React UI） · CLI · MCP
              │
              ▼
adapter    researchdatahub.chat        协议翻译 · 能力表 · SSE 编排
              │
              ▼
agent      researchdatahub.agent       turn / step · 工具回路 · 守卫
              │                    │
              ▼                    ▼
provider   studio.llm           api.toolbox（Service Layer）
           OpenAI 兼容 / Anthropic 兼容      数据源、存储、任务、计划、DBAS
              │
              ▼
secrets    studio.secrets       系统钥匙串 / 0600 文件
```

三条硬规则：

1. **下载引擎不依赖 AI。** `studio.llm` 不被 `scheduler` / `transfer` 引用；
   AI 不可用时，已确认的计划照常执行。
2. **模型不能直接写数据库。** 工具只能调用 `LocalToolbox`，副作用动作先用
   `propose_action` 生成待确认记录。
3. **UNKNOWN 不等于 SUPPORTED。** 能力表决定界面与参数，见第 3 节。

## 2. Provider 配置

`ProviderStore`（`<ai_home>/ai/providers.json`）保存非敏感字段；密钥单独存
`keyring:rdh:<id>` 或 `file:<id>`。配置里只有引用，没有明文。

| 字段 | 说明 |
| --- | --- |
| `provider_id` | 小写标识，同时是预置 id |
| `protocol` | `openai-compatible` / `anthropic-compatible` |
| `base_url` | 官方端点或用户自填中转站 |
| `default_model` / `models` | 运行时从 `GET /models` 获取，用户选择 |
| `api_key_ref` | 凭据引用，非密钥本身 |
| `timeout_seconds` / `max_output_tokens` / `temperature` | 高级项 |

预置目录 `studio/ai_providers.yaml` 是数据驱动的唯一事实源：只收录官方 base_url，
**不写死模型 ID**；每条带 `capabilities` 与 `last_verified_at`。

## 3. 能力登记（Capability Registry）

`researchdatahub.chat.capabilities`

| 能力 | 含义 | 影响 |
| --- | --- | --- |
| `streaming` | 流式输出 | 否 → 前端仍可用，但无逐字效果（当前不出现） |
| `tool_calling` | 函数调用 | 否/未知 → 不发送 `tools`，降级为纯对话 |
| `reasoning` | 推理增量 | 否/未知 → 隐藏「深度思考」开关 |
| `vision` | 图片理解 | 否/未知 → 附件只传文件名与文本摘录 |
| `file_upload` | 附件上传 | 否 → 隐藏回形针 |
| `web_search` / `citation` | 厂商联网搜索与引用 | RDH 不代理 → `UNSUPPORTED` |
| `speech` | ASR / TTS | 否 → 隐藏语音与朗读 |
| `structured_output` | JSON 模式 | 否 → 计划解析仍可用，但更依赖提示 |

状态四值：`SUPPORTED` / `UNSUPPORTED` / `UNKNOWN` / `NOT_CONFIGURED`。
合并顺序：**协议基线 → 目录声明 → 运行时探测**。

运行时探测目前只做一件事：`tool_calling` 为 `UNKNOWN` 时先带工具试一次；上游以
400/404 拒绝，则在**本轮尚无输出**的前提下自动去掉工具重跑，并把结论记在进程内。

## 4. Agent 运行时（turn / step）

参考 DeepSeek Harness（`dsh`，<https://github.com/deepseek-ai/deepseek-harness>，
审计 commit `841f76d3`，MIT，**仅作架构参考、未引入其代码**）的 turn/step 生命周期，
保留 RDH 需要的最小闭环：

* 一次用户输入 = 一个 **turn**；
* turn 内每次模型请求 = 一个 **step**，默认上限 8 步；
* 模型要求调用工具 → 按顺序执行 → 结果写回消息 → 进入下一 step；
* 没有工具调用 → 结束，返回正文与用量。

守卫：

| 守卫 | 行为 |
| --- | --- |
| 最大步数 | 超限抛结构化错误，界面提示缩小任务范围 |
| 重复调用 | 同一工具 + 同一参数执行超过 2 次 → 返回 `duplicate_tool_call_suppressed`，不重复副作用 |
| 工具异常 | 转成 `{ok: false, error}` 回给模型，不打断整轮 |
| 附件缺失 | 发送前校验 `file_id` 存在，缺失直接报错而不是让模型面对空文件 |
| 上下文膨胀 | 历史消息在进入 Agent 前已按"仅角色+文本"压缩；工具结果截断到 4000 字符 |

agent 级工具只有 `update_todo_list`（不改变系统状态，只写事件流）。

### 4.1 与 deepseek-harness 的关系

| dsh 的能力 | RDH 的处理 | 原因 |
| --- | --- | --- |
| turn / step + 工具屏障 | 采纳（本模块） | 让工具调用可回放、可守卫 |
| 事件流（`session/event`） | 采纳（SSE 内容块） | 界面能显示执行轨迹 |
| `todo_write` 工具 | 采纳为 `update_todo_list` | 多步任务可见 |
| 插件体系（Cordis） | 不采纳 | RDH 是模块化单体，插件运行时超出范围 |
| 子代理 / Team | 不采纳 | 下载场景无并行委派需求 |
| 沙箱、终端、LSP、浏览器控制 | 不采纳 | RDH 不执行任意代码 |
| 上下文压缩 / 会话持久化 | 部分采纳 | 历史瘦身；会话按官方 Session 结构落盘 |


## 5. 提示与证据纪律

系统提示（`agent/prompt.py`）要求：

* 先工具核实再回答，工具失败如实说明；
* 多步任务先写待办清单；
* 改变状态的动作必须 `propose_action` 并由用户确认；
* 区分「已核实 / 未核实 / 当前 Provider 不支持」，不得把 UNKNOWN 说成 SUPPORTED；
* 不输出凭据、Cookie 或可执行命令。

## 6. 会话与附件

| 数据 | 位置 | 说明 |
| --- | --- | --- |
| 会话 | `<ai_home>/chat/sessions/<id>.json` | 官方 Session 结构；写入前深度脱敏；id 白名单正则 |
| 附件 | `<ai_home>/chat/files/<id>.{bin,json}` | 单文件 8 MiB、总量 512 MiB；文本类可用于上下文 |
| 旧会话 | `legacy_<conversation_id>` | `POST /api/ai/chat/sessions/import-legacy` 幂等导入 |
| 浏览器缓存 | IndexedDB `chat-demo` | 只存附件原件与导入暂存，不存 Provider Key |

## 7. HTTP 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/ai/chat/v1/status` | Provider、模型、能力表、工具清单 |
| GET | `/api/ai/chat/v1/models` | 兼容官方客户端的探测调用 |
| POST | `/api/ai/chat/v1/messages` | SSE 流式对话（Anthropic 兼容 + RDH 扩展） |
| POST | `/api/ai/chat/v1/files` | 上传附件 |
| DELETE | `/api/ai/chat/v1/files/{id}` | 删除附件 |
| GET/PUT/PATCH/DELETE | `/api/ai/chat/sessions[/{id}]` | 会话列表 / 读取 / 保存 / 改名 / 删除 |
| POST | `/api/ai/chat/sessions/import-legacy` | 旧版规划对话迁移 |
| GET | `/api/setup/status` | 首次向导与凭据中心的状态快照 |
| POST | `/api/setup/complete` | 记录首次向导完成（幂等） |

## 8. 失败与降级

| 情况 | 表现 |
| --- | --- |
| 未配置 Provider | 聊天页顶部提示 + 直达「凭据与连接」；发送时返回 `ai.not_configured` |
| Key 无效（401/403） | 「API Key 无法通过认证」+ 可执行提示，原始摘要放 `raw` |
| 端点 404 | 「服务地址或模型不可用」 |
| 429 / 5xx | 「请求过于频繁」/「服务商暂时不可用」，标记可重试 |
| 模型不支持工具 | 自动降级纯对话，本轮不改写已输出内容 |
| 附件缺失 | `chat.attachment_missing`，列出缺失 id |

错误文案在 `chat/protocol.py::explain_provider_error`，原始信息截断到 400 字符，
且从不包含请求头或密钥。
