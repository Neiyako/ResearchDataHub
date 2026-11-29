# RDH 2.0 第二轮（盲测反馈）交付状态

> 结论标签：`IMPLEMENTED` / `PARTIALLY_IMPLEMENTED` / `NOT_IMPLEMENTED` /
> `VERIFIED` / `UNVERIFIED`。`NOT_RUN` ≠ 通过。
> 更新时间：2026-11-29。基线：第一轮 `studio/` + `api/` + `frontend/`。

## 一、二十项交付对照

| # | 交付项 | 状态 | 证据 / 边界 |
|---|---|---|---|
| 1 | 极简 AI Provider 配置 | IMPLEMENTED / VERIFIED | `frontend/src/views/ProvidersView.vue`（厂商卡片 → Key → 测试 → 选模型 → 保存）；`tests/unit/test_studio/test_provider_presets.py` |
| 2 | 常见厂商预置 | IMPLEMENTED / VERIFIED（地址） | `src/researchdatahub/studio/ai_providers.yaml`：OpenAI、Anthropic、DeepSeek、智谱、Moonshot、百炼、SiliconFlow。base_url 于 2026-11-29 用无凭据 `GET /models` 探测（401=存在）。**模型 ID 不预置**，运行时拉取。 |
| 3 | 自定义 Provider | IMPLEMENTED / VERIFIED | 同页面「自定义服务」+ 高级设置（Base URL、协议、超时、max tokens、temperature） |
| 4 | 自动生成本地 API Key | IMPLEMENTED / VERIFIED | `api/local_auth.py`；`rdh app init`；`tests/unit/test_api/test_local_auth.py`；真实冒烟 401/200 |
| 5 | 首次 Agent 部署提示词 | IMPLEMENTED | `docs/AGENT_DEPLOYMENT.md`、`docs/AGENT_FIRST_INSTALL_PROMPT.md` |
| 6 | 自动 MCP 初始化 | PARTIALLY_IMPLEMENTED | stdio MCP（`rdh-mcp`）文档与命令已给出；**HTTP `/mcp` 挂载 NOT_IMPLEMENTED** |
| 7 | GEE 配置向导 | NOT_IMPLEMENTED | 卡片如实显示「未实现」，不发起请求（`api/source_setup.py`） |
| 8 | NCAR 配置向导 | PARTIALLY_IMPLEMENTED | 三步指引 + 真实连通性探测；凭据写入仍需用户编辑 `sources.yaml` |
| 9 | CDS 配置向导 | PARTIALLY_IMPLEMENTED | 同上；认证是否通过需真实 API 调用，未自动验证 |
| 10 | 原生磁盘目录选择器 | NOT_IMPLEMENTED | 纯浏览器应用无原生目录选择；现有路径输入 + `/api/storage/validate` 校验。需要 Tauri 才能实现 |
| 11 | 简洁网络测速 | IMPLEMENTED / VERIFIED | `GET /api/sources/setup` + 三个卡片 +「测试所有数据源」；只报连通性，不伪造 MB/s |
| 12 | 系统代理与 VPN 引导 | PARTIALLY_IMPLEMENTED | `network/proxy.py`：环境变量 + macOS `scutil` 读取、手动配置、真实链路测试；**代理尚未注入下载传输**；VPN 只给排查步骤（无系统 VPN API） |
| 13 | Chat + MCP AI 工作台 | IMPLEMENTED（Chat）/ PARTIALLY（MCP） | DeepSeek 风格对话页：会话历史、SSE 流式、Markdown、工具卡片、计划卡片、审批卡片；12 个本地工具；确认/派发仍需人工点击。MCP 侧未新增计划工具 |
| 14 | AI 主动配置辅助 | IMPLEMENTED | `propose_action` 提议动作 → 界面审批卡片 → `POST /api/approvals/{id}/confirm` 执行（set_proxy / set_default_provider / dispatch_download）；模型不能直接改配置 |
| 15 | NCAR > GEE > CDS 优先级 | IMPLEMENTED / VERIFIED | `studio/assemble.py` 排序改为 资格 → 能力 → 来源；`tests/unit/test_studio/test_route_priority.py`（7 项，含「不合格 NCAR 不得压过合格 CDS」） |
| 16 | 多数据源独立并发调度 | IMPLEMENTED / VERIFIED（限流） | `repository.claim_tasks(per_source_limit=...)` 在写事务内计数；`tests/unit/test_manifest/test_claim_per_source.py`（5 项）。**动态升降并发 NOT_IMPLEMENTED** |
| 17 | 实时下载监控 | IMPLEMENTED（沿用第一轮） | `DownloadsView.vue` + `/ws/downloads`；本轮未改 |
| 18 | CLI / MCP 兼容 | IMPLEMENTED / VERIFIED（回归） | 仅新增 `rdh app` 命令组；既有命令与 18 个 MCP 工具未改 |
| 19 | 完整测试 | PARTIALLY_IMPLEMENTED | 新增单元/契约/集成测试（含真实 `rdh app init` 生成密钥）；真实厂商 API、真实 NCAR/CDS 取数 `NOT_RUN` |
| 20 | 用户手册 | PARTIALLY_IMPLEMENTED | 新增部署文档；`docs/rdh2/user-guide.md` 尚未按本轮 UI 重写 |

## 二、盲测场景对照（规格 §9）

| 场景 | 状态 | 说明 |
|---|---|---|
| A 非专业用户首次部署 | PARTIALLY_IMPLEMENTED | `rdh app init` 一条命令完成 DB/目录/密钥；MCP 需手动加配置；前端未做欢迎向导 |
| B AI 配置 | IMPLEMENTED / 真实调用 UNVERIFIED | 假客户端与契约测试通过；无真实第三方 Key |
| C 数据源初始化 | PARTIALLY_IMPLEMENTED | GEE 未实现；NCAR/CDS 引导与探测可用，认证未自动验证 |
| D 网络配置 | PARTIALLY_IMPLEMENTED | 系统代理读取、手动代理、测试链路可用；分数据源代理未接线 |
| E AI Chat + MCP | PARTIALLY_IMPLEMENTED | Chat 全链路已实机验证（流式、工具、计划、审批）；MCP 侧未新增计划工具 |
| F 路线优先级 | **PASS** | 7 项单元测试覆盖规格 1–7 条（含 GEE export、CDS 不抢占） |
| G 高并发 | PARTIALLY_IMPLEMENTED | 按源限流真实生效；断点续传/恢复沿用既有测试；动态并发未实现 |
| H 普通用户盲测 | **NOT_RUN** | 需要真人测试者 |

## 三、明确未做（不要向用户宣称可用）

1. GEE 适配器、OAuth 与 Export 任务。
2. HTTP `/mcp` 传输与 MCP 侧计划工具。
3. 原生目录选择器（需要 Tauri 外壳）。
4. 代理注入到 `transfer`（当前只用于探测与测试）。
5. 动态并发调整（基于吞吐/错误率的自适应）。
6. ~~流式输出与工具调用过程 SSE 推送~~（已实现：`/messages/stream`）。
7. 计划确认/派发工具（有意留给人来点确认）。
8. 真实厂商 API 与真实科研数据源端到端（`NOT_RUN`，需凭据与用户授权）。

## 四、复跑命令

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
cd frontend && npm run build
rdh app init --root /tmp/rdh-smoke --json
```

## 五、本轮复跑结果（2026-11-29）

| 检查 | 结果 |
|---|---|
| `.venv/bin/python -m pytest -q` | 退出码 **0**（收集 1901 项，默认套件排除 `network` 标记） |
| `.venv/bin/ruff check src tests` | **All checks passed** |
| `.venv/bin/mypy api/studio/proxy/repository/scheduler` | **no issues** |
| `cd frontend && npm run build` | 成功（含 `vue-tsc --noEmit`） |
| `rdh app init --root /tmp/rdh-smoke --json` | 生成 `local_api_key`（47 字符，0600），目录可写 |
| 真实服务冒烟（127.0.0.1:8799） | `/api/health` 200；无 Key `/api/providers` **401**；带 Key 200；`sources/setup`、`network/proxy`、`sources/policy` 均 200 |
| 浏览器视觉验证 | **PASS**（应用内 Browser preview：新对话、流式气泡、工具卡片、计划卡片、审批卡片均实机操作过） |

## 六、对话界面参考说明

- 没有找到名为 `deepseek-chat-web` 的官方仓库；同名搜索结果多为无许可证的转发实现，未采用。
- 交互参考：[zhu1090093659/deepseek-pp](https://github.com/zhu1090093659/deepseek-pp)
  （Apache-2.0，DeepSeek 网页增强的 agent 工作台：工具权限、执行状态、会话组织）与
  MIT 许可的 Vue 聊天样板。**只借鉴布局与交互模式，未复制代码。**
- 本轮实现：Vue 3 + `marked` + `DOMPurify`（模型输出一律净化）、fetch + ReadableStream
  解析 SSE；后端 OpenAI / Anthropic 两种协议的流式工具调用各自解析，统一事件模型。
