# RDH 2.0 架构

> 定位：**AI plans. RDH executes. Human controls.**
> 本文只描述已落地的结构；未验证能力在 §8 单独标注，不与已实现项混排。
> 第三轮（任务视图 / 验证整合 / 数据源隔离 / 存储位置 / AI 诊断）见
> [`round3-architecture.md`](round3-architecture.md)。

---

## 1. 分层与边界

```
┌──────────────────────────── 入口层 ─────────────────────────────┐
│  Vue 本地应用 (frontend/)   CLI (rdh)   MCP Server (rdh-mcp)     │
└───────────────┬───────────────────┬──────────────────┬──────────┘
                │ HTTP / WS         │ 同进程            │ stdio
┌───────────────▼──────────┐  ┌─────▼──────────────────────▼───────┐
│ api/ (FastAPI)           │  │ 既有 CLI / MCP 入口（未改动）        │
│  路由 · 错误信封 · WS     │  └─────────────────┬──────────────────┘
└───────────────┬──────────┘                    │
                │                               │
┌───────────────▼───────────────────────────────▼──────────────────┐
│ 服务层：studio/service · scheduler/service · manifest/service     │
│         planner · routing · integrity · storage · benchmark      │
└───────────────┬──────────────────────────────────────────────────┘
                │
┌───────────────▼──────────────────────────────────────────────────┐
│ 执行层（既有，未重写）：transfer · scheduler · integrity · storage │
└───────────────┬──────────────────────────────────────────────────┘
                │
┌───────────────▼──────────────────────────────────────────────────┐
│ SQLite Manifest（WAL，唯一事实来源）+ 数据目录                    │
└──────────────────────────────────────────────────────────────────┘
```

关键约束：

* **执行层不依赖 AI、HTTP、Vue**。关闭浏览器、AI 服务失联、MCP 客户端退出都不影响下载。
* HTTP 层只做传输与参数校验，业务规则全在服务层；CLI / MCP / API 共用同一套服务。
* 新代码不反向依赖 `cli/` 与 `interfaces/mcp/`。

---

## 2. 计划的生命周期

```
自然语言需求
  │ studio.conversation（可选 AI；只产出需求草稿）
  ▼
RequirementPayload（extra=forbid，拒绝模型多写的任何字段）
  │ studio.assemble + 本地路由发现
  ▼
DownloadPlan（DRAFT）
  │ studio.validator（结构 → 能力 → 环境）
  ▼
PlanValidationReport（ERROR 阻止确认）
  │ 人工确认（Human controls）
  ▼
PlanVersion CONFIRMED（不可变快照，内容冻结）
  │ studio.bridge → DatasetRequest
  ▼
既有 planner → AcquisitionPlan → scheduler → transfer → integrity → storage
```

### 2.1 证据分级

每条关于数据源的断言必须标注：

| 等级 | 含义 | 是否阻止确认 |
|---|---|---|
| `VERIFIED` | 本地探测/资格验证有证据 | 否（且必须带 evidence） |
| `DECLARED` | 数据源声明，本地未验证 | 否 |
| `INFERRED` | 推断，需人工确认 | 否 |
| `UNSUPPORTED` | 已确认不支持 | **是** |
| `NEEDS_CONFIRMATION` | 关键参数缺失/冲突 | 草稿警告；确认 **是** |

`UNKNOWN` / `NOT_TESTED` **永远不折叠为失败**：草稿阶段是 WARNING，确认阶段升级为 ERROR
（"未验证"不能进入执行队列），但结论文案与错误码都保留"未验证"语义。

### 2.2 路线证据闸门

计划可以携带**任意字符串**的路线状态，因此"计划自报已验证"不能作为证据。
确认阶段要求：

1. 本地路线经验库（`<存储根>/routes.json`）存在该 `route_id` 的记录；
2. 计划里的 `qualification` / `capability_status` 与记录**逐项一致**（大小写归一化）；
3. 记录本身是 `QUALIFIED`。

`POST /plans/{id}/routes/probe` 做能力检查与低字节量探活；
`POST /plans/{id}/routes/qualify` 在提供小型测试文件 URL 时执行真实吞吐基准，
只有基准成功且能力矩阵 PASS 才授予 `QUALIFIED`。

### 2.3 版本规则

* 每次保存草稿或确认都会产生 **version + 1** 与一条不可变快照。
* `CONFIRMED` 的计划拒绝原地编辑；需要修改就新建计划（`parent_version` 指回旧版本）。
* 校验报告按 `(plan_id, plan_digest)` 归档；确认流程必然写一份 `stage=confirm` 报告。

---

## 3. 存储规划（路径先行）

```
变量 × 时间 × 粒度 → TargetSpec → 模板渲染 → StorageTarget[]
```

* 模板白名单：`{dataset}` `{variable}` `{year}` `{month}` `{day}` `{level_kind}`；
  未知占位符、位置参数、`..`、绝对路径一律拒绝。
* 默认文件名随粒度变化（`variable` / `variable-year` / `variable-month`），避免"按年切分却命名成 201001"。
* 体积估算透明：`时间点数 × 网格点数 × 层数 × 变量数 × 4 bytes`；不冒充远端文件大小。
* 确认时探测存储根：可创建、可写、剩余空间 ≥ 估算总量 + 余量；不满足即 **ERROR**。
* 目标列表落 `studio_storage_targets`，下载完成后可按 `request_key` 反查落盘位置。

### 3.1 安全迁移

`storage/migration.py`：

1. 请求下仍有 QUEUED/RUNNING/VERIFYING/RETRY_WAIT/PAUSED 任务 → 拒绝。
2. 校验目标根可写、空间足够（dry-run 不创建目录）。
3. 先校验源文件 sha256 与记录一致；不一致拒绝迁移。
4. 复制到临时文件 → 重算 sha256 → 原子替换。
5. 更新 `files.local_path` 失败则回滚目标文件；源文件在校验失败时保留。

---

## 4. 路线策略

| 策略 | 行为 |
|---|---|
| `bulk-first`（默认） | 优先非 CDS 路线；再按资格 > 能力 > ID 排序 |
| `official-first` | 同上，语义上优先官方请求路线（当前排序实现与 bulk-first 共用，差别体现在候选来源） |
| `best-qualified` | 只看资格/能力，不偏好来源 |
| `user-pinned` | 必须由用户显式指定唯一路线，否则拒绝 |
| `cds-restricted` | 先剔除 CDS；剩余为空则报错，**绝不**自动回退 CDS |

路线由 `routing.RouteIntelligence` 从本地配置与已实现适配器发现；AI 只能审阅，不能生成路线 ID。
`NOT_IMPLEMENTED` / `UNKNOWN` 原样进入计划，不伪装成"数据不存在"。

---

## 5. 执行与实时状态

* 每个作业在独立守护线程里调用既有 `TaskScheduler.run()`；HTTP 层只做控制面。
* 入队是数据库状态转换（`PLANNED → QUEUED`），不是内存队列；进程重启后 `release_expired` + `run` 继续。
* 暂停/恢复/取消/重试/优先级全部复用 `TaskControlService`；每个动作带 `expected_state` 乐观并发检查。
* WebSocket `/ws/downloads` **每秒读一次事实库**推送快照，而不是在 worker 里发布内存事件——
  断线不丢状态、重连立即一致。
* 速度 = 最近 15 秒 `bytes_flushed` 事件字节数 / 15；ETA 仅在速度 > 0 且总量已知时给出，否则为 `null`。

---

## 6. SQLite 与迁移/回滚

* 计划当前版本与快照在**同一事务**内写入，避免"版本号前进但快照缺失"。
* schema v3 全部是 `CREATE TABLE` / `CREATE INDEX`，没有 `ALTER` 既有表、没有删除。
* 迁移幂等：应用启动等价于 `rdh db init`（建目录 + 迁移）。
* **回滚策略**：代码回滚到 v1.2.1 时，旧代码只读 schema_version ≤ 2 的逻辑不会触碰新表；
  如需彻底回退，在停写后执行：
  `DROP TABLE studio_plan_validations, studio_storage_targets, studio_plan_versions, studio_jobs, studio_conversations, benchmark_records, studio_plans;`
  并从 `schema_version` 删除 version=3 的记录。执行前先备份数据库文件。

---

## 7. 凭据安全

* Provider 配置只保存**引用**（`keyring:<id>` / `file:<id>`）。
* 优先系统钥匙串；`keyring` 缺席时退化为 `<home>/ai/secrets.json`（目录 0700、文件 0600、原子写）。
* API 响应不含密钥与引用明文，只返回 `has_secret` 与后端类型。
* 计划、任务日志、模型返回均不含密钥；`HttpLLMClient.__repr__` 也只有 provider id 与协议。
* **API 监听**：默认只绑定回环地址；非回环需要 `--allow-remote`，因为本地 API 没有内置鉴权。
* **静态托管**：SPA 的 catch-all 路由解析路径后必须仍在 `frontend/dist` 内，
  `%2e%2e` 等编码穿越已被测试锁定。
* **AI 不控制落盘**：规划对话会忽略模型输出的 `storage_root`，一律使用服务端配置或用户显式输入。

---

## 8. 实现状态（诚实标注）

| 能力 | 状态 | 证据 |
|---|---|---|
| 计划契约 / 校验 / 版本快照 / 确认闸门 | `IMPLEMENTED` + `VERIFIED` | `tests/unit/test_studio/`（22 项） |
| 存储预分配 / 模板 / 空间检查 | `IMPLEMENTED` + `VERIFIED` | 同上 + `tests/integration/test_rdh2_e2e.py` |
| 安全迁移（dry-run / 校验 / 回滚） | `IMPLEMENTED` + `VERIFIED`（本地文件系统） | `tests/unit/test_storage/test_migration.py`（6 项） |
| AI Provider 管理 + 密钥隔离 | `IMPLEMENTED` + `VERIFIED` | `tests/unit/test_studio/test_provider_security.py` |
| 多轮规划对话 + 严格 JSON | `IMPLEMENTED` + `VERIFIED`（注入 fake LLM） | `tests/unit/test_studio/test_conversation.py` |
| 真实 OpenAI / Anthropic / DeepSeek / GLM 调用 | `IMPLEMENTED` / `UNVERIFIED` | 需要用户提供真实 Key；本仓库测试不联网 |
| 本地 API + WebSocket | `IMPLEMENTED` + `VERIFIED` | `tests/unit/test_api/`（12 项） |
| Vue 应用（9 页，全部接真实接口） | `IMPLEMENTED` + `VERIFIED`（构建 + 浏览器冒烟） | `frontend/`；`npm run build` 通过 |
| 复用既有调度/传输/校验 | `IMPLEMENTED` + `VERIFIED` | `tests/integration/test_rdh2_e2e.py` 真实 HTTP 下载 |
| 真实 NCAR / CDS 重新取数 | `NOT_RUN` | 按既有 ADR-0014 与用户要求，不发起大规模真实下载 |
| 真实网络测速 | `IMPLEMENTED` + `VERIFIED`（本地真实 HTTP） | `tests/unit/test_benchmark/`（7 项）；公网目标由用户自行发起 |
| MCP 新计划工具 | `NOT_IMPLEMENTED` | 既有 18 个工具未改动；新计划工作流目前仅在 API/CLI 面 |

---

## 9. 已知限制

1. 计划预分配的目录目前用于**展示与审计**；既有下载落盘仍是 `raw/<dataset>/<file>`，
   `delivery` 负责把成品复制到用户指定目录。把 `relative_dir` 直接接入传输落盘需要改
   `transfer` 的路径契约，本次未做（避免破坏既有 1768 个测试依赖的不变量）。
2. 测速是同步实现；并发吞吐用线程池，最多 8 路。
3. 前端不提供计划字段的图形化编辑器（只读审阅 + 重新对话/保存草稿）。
