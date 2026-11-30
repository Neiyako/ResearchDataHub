# DeepSeek 官方 Chat Demo 集成记录

> 状态：**已集成并本地验证（Mock Provider）**；真实厂商 API 调用尚未在无凭据环境下验证。

## 1. 上游事实

| 项 | 值 |
| --- | --- |
| 仓库 | <https://github.com/deepseek-ai/chat-demo.git> |
| 版本 | `0.1.4`（`package.json`） |
| Commit | `cdf9617c5f265d58e0e1805635b2c10a3d41284d`（2026-11-24，`chore: release v0.1.4`） |
| 获取日期 | 2026-11-29 |
| 许可证 | MIT，Copyright (c) 2026 DeepSeek |
| 运行时 | React 18.3 + zustand 4.4 + TypeScript；上游用 rspack，RDH 用 Vite |

许可证与原始说明完整保留在：

```
frontend/src/chat/LICENSE.deepseek-chat-demo
frontend/src/chat/README.deepseek-chat-demo.md
frontend/src/chat/README.zh-CN.deepseek-chat-demo.md
```

RDH 没有删除或改写任何版权声明，也没有声称上游项目本身具备 RDH 的业务能力。

## 2. 集成方式：React 岛屿 + 后端适配层

```
Vue 外壳（导航 / 路由 / 设置 / 凭据中心）
└── /assistant  AssistantView.vue
     └── div.rdh-chat-island  ← React root
          └── 官方 chat-demo App（消息列表、输入框、会话侧栏、Markdown/KaTeX/Mermaid）
               └── services/api/client.ts  →  /api/ai/chat/v1/*
                    └── RDH Chat Adapter（Python）
                         └── AgentRuntime（turn / step / 工具回路）
                              └── 已配置的 AI Provider（OpenAI 兼容 / Anthropic 兼容）
```

* **前端**：Vue 只提供挂载点与页面骨架，官方 React 应用负责聊天界面本身。
  两套框架通过 `mountChat(element)` / `unmountChat()` 与 HTTP 边界通信，
  没有 DOM 互相操作。
* **后端**：官方客户端原本直连 `https://api.deepseek.com`。RDH 把 `API_ORIGIN`
  改为同源 `/api/ai/chat`，其余协议形状（Anthropic Messages 兼容的 SSE 事件）保持不变。
* **凭据**：浏览器不再发送 `x-api-key` 或 `Authorization`。密钥只在后端进程内注入
  上游请求（详见 `docs/security/CREDENTIAL_SECURITY.md`）。

## 3. 代码位置

| 路径 | 来源 | 说明 |
| --- | --- | --- |
| `frontend/src/chat/vendor/**` | 上游 `src/**` | 官方组件与状态管理，按第 5 节做了最小改动 |
| `frontend/src/chat/vendor/main.tsx` | 上游 `main.tsx` | 改为导出 `mountChat` / `unmountChat` |
| `frontend/src/chat/rdh-theme.css` | RDH 新增 | 把 `--dsw-*` 变量映射到 RDH 令牌（配色/字体统一） |
| `frontend/src/views/AssistantView.vue` | RDH 新增 | React 岛屿挂载点 |
| `src/researchdatahub/chat/` | RDH 新增 | 协议翻译、能力表、SSE 编排、会话与附件存储 |
| `src/researchdatahub/agent/` | RDH 新增 | turn/step 运行时、todo 工具、系统提示 |
| `src/researchdatahub/api/routes_chat.py` | RDH 新增 | `/api/ai/chat/**` 端点 |

## 4. 保留的官方能力

多会话、会话自动命名、重命名/删除、流式回复、停止生成、消息编辑、重新生成、
消息分支、Markdown、代码高亮、KaTeX、Mermaid、附件上传（按钮/粘贴/拖拽）、
中英文界面、明暗主题、历史导入导出、移动端布局。

能力相关控件按后端能力表显示/隐藏：深度思考、联网搜索、语音输入、朗读在
当前 Provider 未声明支持时不渲染（见第 6 节）。

## 5. RDH 对上游源码的修改（全部在 `vendor/` 内，可逐条审查）

| 文件 | 修改 | 原因 |
| --- | --- | --- |
| `services/api/client.ts` | 端点改为 `/api/ai/chat`；请求带 `credentials: same-origin`；不再发送 Key | 浏览器不得持有长寿命密钥 |
| `services/settings.ts` | `apiKey` 变为常量 `rdh-local-session`，不写 localStorage；默认语言改为中文 | 防止 Key 落入浏览器存储 |
| `components/settings/SettingsDialog.tsx` | 删除 API Key 编辑区，保留主题/语言/朗读/位置/历史管理 | 密钥改由「凭据与连接」页管理 |
| `app/App.tsx` | 去掉 `ensureApiKey()`；启动时迁移旧会话、加载能力表；未配置 Provider 时显示入口 | 与 RDH 配置流程对齐 |
| `services/chat/db.ts` | 会话改为服务端持久化（`/api/ai/chat/sessions`）；附件原件与导入暂存仍在 IndexedDB；新增 `migrateBrowserSessions`、`importLegacyPlanningSessions` | 单一会话系统 + 不丢历史 |
| `services/api/types.ts` | `ChatModel` 由固定两个型号改为 `string` | RDH 支持任意 Provider |
| `services/api/parseEvent.ts`、`services/chat/reply.ts`、`services/chat/types.ts` | 新增 `tool_use`、`tool_result`、`rdh_step`、`rdh_todos`、`rdh_notice` 内容块 | 展示 agent 工具轨迹与待办 |
| `components/messages/AgentTrace.tsx` | RDH 新增组件 | 工具卡片、步骤、待办、降级提示 |
| `components/chatInput/ChatInput.tsx`、`components/messages/ReadAloudButton.tsx` | 按能力表开关思考/搜索/语音/附件/朗读 | UNKNOWN 不得当成可用 |
| `i18n/{zh,en}.ts` | `appName` 改为 `RDH Agent` | 避免把 RDH 集成版说成官方 Demo |

其余组件、状态管理、渲染器与样式模块未改动。

## 6. 后端协议契约

RDH 实现的是官方客户端期望的 **Anthropic Messages 兼容形状**，并加上 RDH 扩展块：

| 事件 / 块 | 方向 | 说明 |
| --- | --- | --- |
| `message_start` | 服务端 → 客户端 | 流 id、模型 |
| `content_block_start` (`rdh_step`) | 服务端 → 客户端 | 第几次模型请求（扩展） |
| `content_block_delta` (`text_delta` / `thinking_delta`) | 服务端 → 客户端 | 正文与推理增量 |
| `content_block_start` (`tool_use`) | 服务端 → 客户端 | 本地工具调用（扩展） |
| `content_block_start` (`tool_result`) | 服务端 → 客户端 | 工具结果（扩展） |
| `content_block_start` (`rdh_todos`) | 服务端 → 客户端 | 任务清单（扩展） |
| `message_delta` | 服务端 → 客户端 | `stop_reason`、用量、`title`（自动命名） |
| `message_stop` | 服务端 → 客户端 | 结束 |
| `error` | 服务端 → 客户端 | 人类可读错误 + `raw` 原始摘要 |

请求侧：`system`、`messages`（含 `latest_reminder`）、`thinking`、`tools`、`title` 会被
解析；RDH 只保留对话语义，历史思考块与工具块不回传（它们是轨迹，不是上下文）。

## 7. 升级上游版本的方法

1. 在干净目录 `git clone --depth 50 https://github.com/deepseek-ai/chat-demo.git`；
2. 记录新的 commit 与 `package.json` 版本；
3. 对比 `src/` 与 `frontend/src/chat/vendor/`：优先**重新复制上游文件**，再按第 5 节
   逐条重放修改（修改点都有 `RDH 适配` / `RDH 扩展` 注释，可用 grep 定位）；
4. 若上游新增依赖，更新 `frontend/package.json`；
5. `npm run build` 通过后，用 `tests/unit/test_api/test_chat_adapter.py` 与手动
   浏览器流程回归（docs/testing/FOURTH_ROUND_TEST_REPORT.md）；
6. 更新本文档的版本、commit 与修改表。

## 8. 二次开发边界

* 上游代码只作为**聊天界面实现**使用，不包含 RDH 的业务逻辑、密钥处理或工具执行。
* RDH 的业务能力（数据源、下载、存储、DBAS）全部经由 `LocalToolbox` 与 Service Layer；
  模型无法绕过它直接改数据库。
* 任何"看起来像官方能力"的控件，如果没有后端能力声明支持，必须隐藏或禁用。
