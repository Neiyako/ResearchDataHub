# 第四轮盲测：DeepSeek 官方聊天集成与凭据向导 — 测试报告

> 日期：2026-11-29
> 范围：官方 chat-demo 集成、RDH agent 运行时、能力表、会话迁移、凭据中心与首次向导
> 环境：macOS（Darwin 27.0.0）、Python 3.13.13（venv）、Node 24.14.1、npm 11.11.0
> 真实厂商凭据：**未提供**，因此外部 API 调用一律记为 NOT_RUN。

## 0. 结论

**CONDITIONAL_PASS** —— 本地端到端链路（官方 React UI → RDH 适配层 → agent 工具回路 →
Provider 协议）已用真实代码路径与本地 Mock Provider 验证通过；静态检查与自动化测试全绿。
真实厂商 API、官方 UI 的全部交互特性、首次向导的 8 个场景尚未逐一验证，未达成项在第 4 节逐条列出。

## 1. 自动化检查

| 检查 | 命令 | 结果 |
| --- | --- | --- |
| 前端类型检查 + 构建 | `cd frontend && npm run build` | **PASS**（`vue-tsc --noEmit` + `vite build`；`AssistantView` 490.6 kB / gzip 166 kB） |
| 新增后端单测 | `.venv/bin/python -m pytest tests/unit/test_api/test_chat_adapter.py -q` | **PASS**（6 passed） |
| API + Studio 回归 | `.venv/bin/python -m pytest tests/unit/test_api tests/unit/test_studio -q` | **PASS**（128 passed） |
| 静态检查 | `ruff check src/researchdatahub tests/unit/test_api/test_chat_adapter.py` | **PASS** |
| 类型检查 | `mypy src/researchdatahub/agent src/researchdatahub/chat src/researchdatahub/api/routes_chat.py src/researchdatahub/api/routes_setup.py` | **PASS**（no issues in 12 files） |

新增测试覆盖的事实：

| 测试 | 验证内容 |
| --- | --- |
| `test_agent_stream_emits_tool_round_trip` | 两轮工具回路：`rdh_step` → `tool_use` → `tool_result` → `rdh_todos` → `text`；`message_start`/`message_stop` 顺序；标题生成；响应中不含 Provider Key |
| `test_status_reports_capabilities_without_secret` | 状态接口含能力表与工具清单，且不含密钥 |
| `test_sessions_round_trip_and_scrub` | 会话保存/列表/改名/删除；`api_key` 字段被丢弃 |
| `test_session_id_traversal_is_rejected` | `../../etc/passwd`、超长 id 等被拒绝 |
| `test_upload_and_delete_attachment` | 附件上传返回官方 Files API 形状并可删除 |
| `test_legacy_import_is_idempotent` | 旧规划对话迁移一次成功、二次为 0 |

## 2. 浏览器端验证（真实运行）

启动：`python -m researchdatahub.api.app --port <port> --root /tmp/rdh-preview`，
前端使用 `frontend/dist`；上游模型用本地 Mock（OpenAI 兼容，返回工具调用后返回正文）。

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| 首次启动自动弹出向导 | **PASS** | 截图：欢迎页、6 步进度条、可「稍后配置」 |
| 未配置 Provider 时的聊天页 | **PASS** | 顶部提示「还没有可用的 AI 服务商」+ 直达配置链接 |
| 配置 Mock Provider 后对话 | **PASS** | 发送后 2 个 step；工具卡片 `update_todo_list`、`list_data_sources` 均显示「完成」 |
| 工具轨迹渲染 | **PASS** | 「步骤 1 / 8」「步骤 2 / 8」、待办清单、最终正文依次出现 |
| 会话自动命名 | **PASS** | 侧栏出现用户首句作为标题 |
| 会话服务端持久化 | **PASS** | `<ai_home>/chat/sessions/<id>.json` 存在，标题与消息正确 |
| 浏览器不存 Provider Key | **PASS** | `localStorage` 为空；页面无 `sk-` 字符串 |
| 会话文件不含 Key | **PASS** | `grep -c sk-mock` = 0 |
| 能力表驱动 UI | **PASS** | 未声明 `reasoning`/`web_search`/`speech` 时，思考/搜索/语音/朗读控件不渲染 |
| 控制台错误 | **PASS**（无） | `preview_console_logs` 空 |
| 存储权限 | **PASS** | `chat/` 0700，会话文件 0600 |

## 3. 需求条目对照

| 需求 | 状态 | 说明 |
| --- | --- | --- |
| 获取并审计官方仓库（README/LICENSE/源码） | PASS | commit `cdf9617…`，MIT，见 `DEEPSEEK_CHAT_INTEGRATION.md` |
| 保留 LICENSE 与版权 | PASS | `frontend/src/chat/LICENSE.deepseek-chat-demo` 等 |
| Vue 外壳 + React 聊天岛屿 | PASS | `AssistantView.vue` + `mountChat()` |
| 浏览器不持有 Provider Key | PASS | 前端常量 + 后端注入 |
| 不写 localStorage / IndexedDB | PASS | 实测 localStorage 为空；IDB 仅附件与导入暂存 |
| 统一 Chat API Adapter | PASS | `/api/ai/chat/v1/messages` |
| Provider 协议兼容（OpenAI / Anthropic） | PASS（代码）/ NOT_RUN（真实厂商） | 两套翻译均在 `studio/llm` 既有路径上 |
| 能力登记四态 | PASS | `chat/capabilities.py`，UNKNOWN 不折叠成 SUPPORTED |
| MCP / Service Layer 工具接入 | PASS | `LocalToolbox` 27 个工具挂到 agent |
| 工具状态与结果展示 | PASS | `AgentTrace.tsx` + RDH 扩展块 |
| 工具失败与重复副作用防护 | PASS | 结构化失败回传；同参数调用 >2 次被抑制 |
| 用户确认机制 | CONDITIONAL_PASS | 复用 `propose_action` + 审批接口；未在聊天 UI 内联审批卡片 |
| 会话迁移 | PASS（旧规划对话）/ CONDITIONAL_PASS（浏览器旧会话） | 服务端导入幂等；IndexedDB 旧会话在首次打开时上迁，未做大数据量验证 |
| 凭据中心（四类分开） | PASS | `/connections` |
| AI 配置向导 | PASS | 选择 → 指导 → 粘贴 → 测试 → 发现模型 → 保存 |
| 高级配置默认隐藏 | PASS | `details` 折叠；高级项不出现 |
| 首次启动向导 | PASS（结构 + 运行）/ NOT_RUN（8 场景） | 见第 4 节 |
| 数据源配置向导 | CONDITIONAL_PASS | 状态卡片、步骤说明、连通性测试已有；**界面内录入数据源凭据未实现**，仍走 `sources.yaml` + 环境变量 |
| GEE | NOT_RUN | 未实现适配器，状态如实显示 `NOT_IMPLEMENTED` |
| 人类可读错误 | PASS | `explain_provider_error` + 前端 `explain()` |
| 风格统一 | PASS | `rdh-theme.css` 映射 `--dsw-*` → RDH 令牌；默认中文、标题 `RDH Agent` |

## 4. 未验证 / 未实现（如实列出）

| 项 | 状态 | 原因 |
| --- | --- | --- |
| 真实 DeepSeek / OpenAI / Anthropic / GLM / Kimi / 百炼 / SiliconFlow 调用 | NOT_RUN | 没有可用凭据；仅用本地 Mock 验证协议路径 |
| 官方 UI 的编辑 / 重新生成 / 分支切换 / 停止生成 | NOT_RUN | 代码保留但未逐项点测 |
| Markdown / KaTeX / Mermaid 实际渲染 | NOT_RUN | 构建通过，未用含公式/图表的回答验证 |
| 附件在 UI 中的上传与展示 | NOT_RUN（API 层 PASS） | 后端接口测试通过，浏览器未点测 |
| 历史导入导出（ZIP） | NOT_RUN | 未做 ZIP 往返测试 |
| 移动端布局 | NOT_RUN | 仅在 1280×900 视口下检查 |
| 首次向导场景 A–H（新用户/多厂商/自定义中转/仅 GEE/CDS 失败/跳过 DBAS/中途退出） | NOT_RUN | 需要多组真实或独立 Mock 配置，本轮未逐一执行 |
| 聊天内联审批卡片 | 未实现 | 目前审批走既有 `/api/approvals` 页面流程 |
| GEE 适配器与 OAuth | 未实现 | 维持 `NOT_IMPLEMENTED` |
| 数据源凭据的界面录入与加密存储 | 未实现 | 仍由 `configs/sources.yaml` 的 `env:` 引用提供 |
| 附件图片送入视觉模型 | 未实现 | `vision` 未声明支持时只传文件名；RDH 的 LLM 客户端尚无图片块通道 |
| 语音输入 / 朗读 | 未实现（隐藏） | RDH 后端未代理 ASR/TTS，能力表为 `UNSUPPORTED` |

## 5. 复现方式

```bash
# 1) 构建前端
cd frontend && npm install && npm run build

# 2) 启动本地服务（默认只监听 127.0.0.1）
cd .. && .venv/bin/python -m researchdatahub.api.app --port 8765

# 3) 打开 http://127.0.0.1:8765/connections 配置 AI 服务商
#    或在首次向导里完成配置

# 4) 运行自动化检查
.venv/bin/python -m pytest tests/unit/test_api/test_chat_adapter.py -q
.venv/bin/python -m ruff check src/researchdatahub
.venv/bin/python -m mypy src/researchdatahub/agent src/researchdatahub/chat
```

Mock Provider 复现：本地起一个 OpenAI 兼容服务（`/v1/models` + `/v1/chat/completions` SSE），
在「高级设置」里填该地址为 Base URL 即可；本轮用它验证了工具回路与 UI 渲染。

## 6. 判定说明

* 说 PASS 的项，都有命令输出、测试名或浏览器截图/状态作为证据；
* 说 CONDITIONAL_PASS 的项，功能存在但只覆盖了部分路径；
* 说 NOT_RUN 的项不是"可能没问题"，而是**没有证据**；不得在发布说明里当成已完成。
