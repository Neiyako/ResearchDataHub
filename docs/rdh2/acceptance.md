# RDH 2.0 验收对照

> 第一轮验收。第二轮（盲测反馈）的状态、证据与未实现项见
> [`round2-status.md`](round2-status.md)。

> 结论只用 `PASS` / `CONDITIONAL_PASS` / `FAIL` / `NOT_RUN` / `INSUFFICIENT_EVIDENCE`。
> 每条给出可复跑的证据；`NOT_RUN` 不等于通过。

| # | 验收条件 | 结论 | 证据 / 说明 |
|---|---|---|---|
| A | Vue 本地应用可配置 AI API | **PASS** | `frontend/src/views/ProvidersView.vue`；`tests/unit/test_api/test_api_contract.py::test_provider_key_never_returned` |
| B | 自然语言制定下载计划 | **CONDITIONAL_PASS** | 对话链路有测试（`test_conversation.py`，注入 fake LLM）；**真实厂商接口未验证**（无 Key，`UNVERIFIED`） |
| C | AI 输出经本地严格校验 | **PASS** | `studio/validator.py`；`test_plan_lifecycle.py` 覆盖 UNKNOWN/UNSUPPORTED/容量不足；伪造的路线资格被 `route.unverified_route` / `route.claim_mismatch` 拒绝（`test_rdh2_e2e.py`） |
| D | 执行前审核路线与目录规划 | **PASS** | `frontend/src/views/PlanDetailView.vue`；`GET /plans/{id}/storage-preview` |
| E | CDS 不是默认路线 | **PASS** | `assemble.select_route` 默认 `bulk-first` 且 CDS 排后；`test_policy_defaults_do_not_treat_cds_as_default` |
| F | 不兼容数据源不自动替代 | **PASS** | 计划路线来自本地路由；`UNSUPPORTED` 断言为 ERROR；`test_cds_restricted_policy_never_selects_cds` |
| G | 提前确定下载路径 | **PASS** | `StorageTarget` 在确认时固化到 `studio_storage_targets`；`test_storage_targets_are_predetermined` |
| H | 自动拆分请求 + 有界并发 | **PASS** | 既有 `planner` + `scheduler`；`tests/integration/test_rdh2_e2e.py` 真实 HTTP 下载完成 |
| I | 下载不依赖 AI API | **PASS** | 执行路径无 LLM import；E2E 未配置任何 AI |
| J | 刷新/重启后恢复任务 | **PASS** | 状态在 SQLite；复用 `release_expired`/`recover`；`/api/downloads/snapshot` 读取事实库 |
| K | 前端监控/暂停/恢复/调整 | **PASS** | `DownloadsView.vue`；`test_api_contract.py` 动作端点；底层 `TaskControlService` 有既有测试 |
| L | 修改存储配置并安全迁移 | **CONDITIONAL_PASS** | 迁移有 6 项测试（含 md5、损坏拒绝、活动任务阻断）；"修改全局根"当前需编辑 `defaults.yaml` 并重启（界面只读展示），单计划可覆盖根且执行器会采用它 |
| M | 真实网络吞吐测试 | **PASS** | `benchmark/probe.py` 真实 socket/TLS；`test_benchmark_probe.py` 7 项（真实本地 HTTP） |
| N | 验证文件与科学数据完整性 | **PASS** | 复用 `integrity` 六层；E2E 断言 `complete=true` 且文件字节完全一致 |
| O | 原有 CLI / MCP 正常 | **PASS** | 未改动入口；完整测试套件回归见 §基线（含 18 工具契约测试） |
| P | Mock 环境端到端 | **PASS** | `tests/integration/test_rdh2_e2e.py`（5 项，含伪造资格被拒；无真实 AI / 无真实科研数据源） |
| Q | 未虚假标记真实数据源能力 | **PASS** | `docs/rdh2/architecture.md` §8；`/api/sources` 对未实现/未验证如实标注 |
| R | 完整安装/启动/操作文档 | **PASS** | `docs/rdh2/user-guide.md` |

## 明确未验证 / 未实现

| 项 | 状态 | 原因 |
|---|---|---|
| 真实 OpenAI / Anthropic / DeepSeek / GLM 调用 | `UNVERIFIED` | 需要用户提供真实 API Key；测试不联网 |
| 真实 NCAR / CDS 取数 | `NOT_RUN` | 依既有 ADR-0014 与用户指令，未发起真实抓取 |
| 公网目标测速 | `NOT_RUN` | 测速模块真实可用，但未替用户向第三方发起网络请求 |
| MCP 新增计划工具 | `NOT_IMPLEMENTED` | 既有 18 工具未改动；新工作流目前经 HTTP API |
| 计划预分配目录直接作为传输落盘目录 | `NOT_IMPLEMENTED` | 需修改 `transfer` 路径契约；当前由 `delivery` 复制到用户目录（见架构 §9） |
| Windows | `UNVERIFIED` | 未在 Windows 上运行 |
