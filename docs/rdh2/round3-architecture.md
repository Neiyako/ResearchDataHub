# 第三轮架构变化

> 范围：任务视图、验证整合、数据源隔离、存储位置、AI 诊断。
> 只写**已落地且可复跑**的结构；未验证项在 §6 单独标注。

---

## 1. 总体：新增了哪些层

```
前端 5 个导航页
  Home / Downloads(+TaskDetail) / AI Assistant / Sources / Settings
        │  HTTP + WS
        ▼
api/
  task_view.py          ← 新增：用户级任务聚合（只读视图，不建表）
  downloads_service.py  ← 新增：视图级动作（重新验证 / 重试 / 移除 / 清理）
  source_status.py      ← 新增：按源隔离状态视图
  toolbox.py            ← 扩展：12 → 26 个 AI 工具
        │
        ▼
integrity/revalidation.py ← 新增：下载后再次验证 + 失败文件重试
scheduler/source_isolation.py ← 新增：按数据源切分执行域
storage/settings.py       ← 新增：用户可改的数据根 + 结构化路径体检
        │
        ▼
SQLite（v4）+ 本地文件系统
```

**没有新增第二套队列、数据库或服务实例**：隔离靠资源边界与接口，不靠复制应用。

---

## 2. Task Aggregation（用户级任务视图）

### 2.1 关系

```
requests(request_id=plan_id-vN)  --extensions["rdh.plan_id"]-->  studio plan
      │
      └── tasks（文件级） ── files ── integrity_reports
```

* **视图键** = `requests.extensions["rdh.plan_id"]`；缺失时退回 `tasks.plan_id`。
  同一份计划的多个版本（v1、v2…）与多次执行（不同 job）会落进同一个视图。
* **不建表**：视图全部由 SQLite 分组查询 + 内存合并得到，永远与事实库一致。
* **状态是派生的**：`PLANNED / QUEUED / RUNNING / PAUSED / COMPLETED /
  COMPLETED_WITH_ISSUES / FAILED / CANCELLED`。任何失败都不会被折叠成成功。

### 2.2 标题

`derive_title()`：`产品 · 关键变量 · 时间范围`；变量 > 2 个折叠成
`xxx, yyy 等 N 个变量`，完整清单进 `description`。

### 2.3 接口

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/downloads/views` | 用户级任务列表（`include_archived` 可选） |
| GET | `/api/downloads/views/{view_id}` | 任务详情（需求 / 计划 / 目标 / 文件 / 校验 / 重试 / 事件 / 底层任务） |
| POST | `/api/downloads/views/{view_id}/revalidate` | 重新验证 |
| POST | `/api/downloads/views/{view_id}/retry-failed` | 重试失败文件 |
| POST | `/api/downloads/views/{view_id}/archive` · `/unarchive` | 移除 / 恢复记录（软删除） |
| POST | `/api/downloads/views/{view_id}/cleanup-files` | 清理文件（`confirm=false` 预演） |

旧的 `/api/downloads/tasks`、`/api/downloads/snapshot`、`/ws/downloads` **语义不变**；
WS 帧新增 `views` 字段，旧字段不动。

---

## 3. Validation Integration（验证并入生命周期）

* 引擎侧**本来就在** `TaskExecutor` 里自动验证：`RUNNING → VERIFYING →
  IntegrityChecker.check → commit_staging → COMPLETED`；不通过则 `QUARANTINED` + 隔离文件。
* 本轮只做两件事：
  1. 把 `integrity_reports` 聚合进任务卡片与详情（`IntegritySummary`）；
  2. 增加 `RevalidationService`：对**已落盘**文件重跑六层链，报告**追加**不覆盖
     （`checker_id="revalidation-v1"`，文件不存在时记 `FAILED` + `missing=True`）。
* 状态一致性：`UNKNOWN` / `SKIPPED` 都不算通过；`COMPLETED_WITH_ISSUES` 是独立的
  用户级状态，不会显示成"下载完成"。

### 3.1 失败文件重试

终态（`FAILED` / `QUARANTINED`）在状态机里**不可离开**。因此重试是**派生新任务**：

```
FAILED task ──> new task "<id>-r1"（PLANNED → QUEUED，沿用原 plan_id/request_id/asset）
```

原任务及其审计链原样保留。新任务与旧任务同属一个 acquisition plan，
`ExecutionManager.resume(plan_id)` 复用已落库的执行计划（不重新发现/规划）继续跑。

---

## 4. Source Isolation（数据源隔离执行）

### 4.1 边界

| 共享 | 隔离 |
|---|---|
| SQLite、事件表、`TaskExecutor`、存储后端、IntegrityChecker | 线程组、领取过滤、并发额度、限流窗口、熔断器、健康状态、暂停开关、传输实例（连接池 + 代理）、指标 |

### 4.2 机制

* **领取边界**：`claim_tasks(source_id=...)` —— 一个源的 worker 只会领到自己的任务。
* **资源边界**：每源 `workers_per_source` 个线程，默认
  `min(per_source_limit, max_workers / 源数)`；
  每源独立 `TransportPool`（由 `context.transports_for_source()` 构建）。
* **故障边界**：`SourceExecutionRegistry` 为每个源维护
  `consecutive_failures` / `circuit_open_until` / `health` / `metrics`。
  连续失败达阈值只熔断该源；校验失败（`QUARANTINED`）是数据问题，**不推进**熔断计数。
* **暂停**：`source_runtime` 表持久化（重启仍生效）；暂停的源本轮直接结束领取，
  其它源不受影响。恢复时 `resume_for_source(source_id)` 只重启**涉及该源**的暂停作业。
* **限流**：`SourceConfig.rate_limit_per_minute` 在注册表里做 60 秒滑动窗口计数。

### 4.3 故障隔离矩阵（对应需求 §3.4）

| 场景 | 结果 |
|---|---|
| CDS 限流 | CDS 线程等待/结束，NCAR 线程继续 |
| NCAR 连接失败 | 只有 NCAR 任务失败 |
| GEE 排队 | 不占 NCAR 线程（线程按源分配） |
| 单源退避 | `RETRY_WAIT` 释放线程，其它源无影响 |
| 单源暂停 | 该源停止领取，其它源继续（测试覆盖） |
| 单源代理错误 | 只有该源的传输实例用错代理 |
| 单源认证失败 | 表现为该源任务 `FAILED`，不触发全局失败 |
| 单源重试 | 按任务重试，不占全局线程 |
| 单源故障不触发他源重试 | 重试与源无关地按任务判定 |
| 独立指标 | `/api/sources/status` 逐源输出 |

---

## 5. Storage System

* **两个根分离**：应用状态根（数据库、日志、AI 配置）在启动参数决定的
  `storage_root`；**数据根**是用户可改的 `default_data_root`。
* 优先级：`任务覆盖 > 项目 > 全局设置(storage.json) > defaults.yaml`
  （`resolve_data_root()` 一处实现）。
* "任务级覆盖"就是**计划级覆盖**：对用户而言一份计划就是一个任务，计划的
  `storage.root` 在确认时冻结进版本快照；聊天时传的 `storage_root` 也走同一条路径。
* "项目默认"目前只有**解析逻辑**（`per_project` 字段 + 优先级），还没有对应的
  项目实体与 UI——这是刻意留白，避免为了一个字段发明项目模型。
* 设置写入 `<ai_home>/storage.json`（0600 + 原子替换），不改 YAML。
* **结构化路径体检**（`probe_directory`）返回
  `VALID / NOT_EXISTS / READ_ONLY / PERMISSION_DENIED / INSUFFICIENT_SPACE /
  INVALID_PATH / STORAGE_UNAVAILABLE` + 剩余空间 + 挂载点 + 是否外置卷，
  写权限用**立即删除的临时探针文件**验证。
* 目录浏览 `/api/storage/browse` 是后端真实 `scandir`（不是模拟选择器）。
* 修改默认根**不移动历史数据**：已确认计划在版本快照里冻结了 `storage.root`。
* 已有数据的迁移仍走 `storage/migration.py`（dry-run → 复制 → 重算 sha256 → 替换记录）。

### 5.1 数据库迁移 v4

```sql
ALTER TABLE tasks ADD COLUMN archived_at TEXT;   -- 移除记录（软删除）
CREATE INDEX idx_tasks_archived ON tasks(archived_at);
ALTER TABLE files ADD COLUMN deleted_at TEXT;    -- 清理文件（保留记录）
CREATE TABLE source_runtime (                    -- 按源暂停/健康，跨重启保持
  source_id TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0,1)),
  health TEXT NOT NULL DEFAULT 'UNKNOWN', last_error TEXT, updated_at TEXT NOT NULL
);
```

纯增量、旧库可直接升级；`tests/unit/test_manifest/test_migration_v4.py` 覆盖
"v3 库升级到 v4 且数据不丢"。

---

## 6. AI Diagnostics

* 工具白名单（26 个）分四组：数据源、网络代理、存储、下载/校验 + 5 个 `diagnose_*`。
* 全部走既有 Service/Repository，**没有**任意 SQL / Shell / Python 入口。
* 有副作用的动作统一 `propose_action` → 审批卡片 → `/api/approvals/{id}/confirm`：
  `dispatch_download` / `set_default_provider` / `set_proxy` / `retry_failed_files` /
  `pause_source` / `set_storage_root` / `cleanup_task_files` / `archive_task_record`。
* 回答格式由系统提示固定：结论 → 原因 → 影响范围 → 建议动作，技术细节按需展开。

### 6.1 未接入 AI 的部分（明确标注）

* 真实第三方 Provider 的端到端调用：**NOT_RUN**（无凭据）。
* GEE 适配器：**NOT_IMPLEMENTED**（沿用第二轮状态，本轮未改）。
* 原生系统目录对话框：**不适用**（纯浏览器应用无法打开系统对话框；
  当前实现是后端真实目录浏览，不是模拟选择器）。

---

## 7. 新增 / 变更端点清单

| 方法 | 路径 | 说明 | 是否破坏兼容 |
|---|---|---|---|
| GET | `/api/downloads/views` | 用户级任务列表 | 新增 |
| GET | `/api/downloads/views/{id}` | 任务详情 | 新增 |
| POST | `/api/downloads/views/{id}/revalidate` | 重新验证（追加报告） | 新增 |
| POST | `/api/downloads/views/{id}/retry-failed` | 重试失败文件（派生新任务） | 新增 |
| POST | `/api/downloads/views/{id}/archive` · `/unarchive` | 移除 / 恢复记录（软删除） | 新增 |
| POST | `/api/downloads/views/{id}/cleanup-files` | 清理文件（`confirm=false` 预演） | 新增 |
| POST | `/api/downloads/views/{id}/reveal` | 在文件管理器中显示存储目录（参数列表、无 shell、仅白名单路径） | 新增 |
| GET | `/api/sources/status` | 按源隔离状态与指标 | 新增 |
| POST | `/api/sources/{id}/pause` · `/resume` | 按源独立启停 | 新增 |
| GET | `/api/storage/config` | 增加 `state_root` / `default_data_root` / `custom_data_root` | 只加字段 |
| PUT | `/api/storage/settings` | 保存用户数据根 | 新增 |
| POST | `/api/storage/probe` | 结构化路径体检 | 新增 |
| POST | `/api/storage/browse` | 真实目录浏览 | 新增 |
| POST | `/api/storage/create-dir` | 创建目录并复检 | 新增 |
| GET | `/api/storage/preview` | 目录结构预览 | 新增 |
| GET | `/api/storage/usage` | 改为相对**数据根**统计，并返回 `root` | 语义修正（只加字段） |
| GET | `/api/system/dashboard` | 增加 `views` 与 `sources` | 只加字段 |
| WS | `/ws/downloads` | 帧内增加 `views` | 只加字段 |

未改动（保持兼容）：`/api/downloads/tasks`、`/api/downloads/snapshot`、
`/api/downloads/tasks/{id}/{action}`、`/api/validation/{request_id}`、`/api/plans*`、
`/api/jobs*`、`/api/providers*`、`/api/conversations*`。

### 7.1 AI 工具（26 个）

* 数据源：`list_data_sources`、`get_source_status`、`test_source_connection`、
  `test_all_sources`、`get_source_metrics`、`get_source_queue_status`、
  `get_source_worker_status`、`benchmark_source_download`
* 网络：`probe_network`
* 存储：`get_storage_config`、`get_storage_status`、`validate_storage_path`、
  `inspect_storage_space`
* 下载/校验：`list_download_tasks`、`get_download_snapshot`、`list_download_views`、
  `get_download_view`、`get_failed_files`、`get_task_errors`、`list_plans`、
  `get_environment_status`、`list_ai_providers`
* 诊断：`diagnose_source_failure`、`diagnose_slow_download`、
  `diagnose_download_integrity`、`diagnose_storage_failure`、`diagnose_task_failure`
* 动作（必须人工确认）：`propose_action`

说明：这些是 **AI 助手** 的本地工具（`api/toolbox.py`），与 `rdh-mcp` 的 MCP 工具集
是两套清单；MCP 侧本轮未改（`docs/mcp.md` 仍适用）。
