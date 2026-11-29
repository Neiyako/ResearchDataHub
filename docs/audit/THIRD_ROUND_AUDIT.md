# RDH 第三轮审计：产品精炼与架构纠正

> 审计时间：2026-11-29　分支：`feat/rdh2-local-workbench`
> 基线提交：`fa66e45`（工作区含第二轮未提交改动）
> 审计方法：读源码 + 跑基线测试 + 用 `grep` 验证"文档声称存在"的能力是否真的接到执行链。
> 本文件只记录**可从代码复现的观察**；推测一律标注 `INFERRED`，未验证标 `UNVERIFIED`。

---

## 0. 结论摘要

| 编号 | 问题 | 真实根因（一句话） | 严重度 |
|---|---|---|---|
| 1 | 下载中心不可读 | 前端直接渲染 `tasks` 表，**不存在用户级 Task View 聚合层**；`/api/downloads/tasks` 返回的是 文件级任务 | 高 |
| 2 | 验证是独立模块 | 引擎侧**已经**自动验证（`TaskExecutor` → `VERIFYING` → `IntegrityChecker`），但结果没有被聚进任务视图，前端另有一个"验证报告"页按 `request_id` 手工查询 | 中 |
| 3 | 数据源互相影响 | 单个 `DefaultTaskScheduler`、**一个全局 worker 线程池**；`per_source_limit` 只是领取 SQL 里的并发计数，**没有任何按数据源的队列 / Worker / 熔断 / 暂停边界** | **高（架构）** |
| 4 | 存储位置不可控 | 存储根只来自 `configs/defaults.yaml`，运行时无法修改；`/api/storage/validate` 只返回 `ok + 一句 detail`，没有结构化状态、没有目录创建、没有浏览、没有磁盘/挂载识别 | 高 |
| 5 | 高级诊断是独立页 | `BenchmarkView.vue`（导航"高级诊断"）是独立页面；AI 工具集只有 12 个只读工具，缺 `get_source_metrics` / `get_failed_files` / `diagnose_*` 一类排障能力 | 中 |

**一句话总判断**：第 2 项在引擎层已经解决、只是没到界面；第 1、3、4、5 项是真实缺口，其中第 3 项是架构缺陷。

---

## 1. 当前架构（实际代码）

```
CLI (rdh)          MCP (rdh-mcp)          HTTP (rdh-api)  ── frontend (Vue 3 + Vite)
   │                    │                       │
   └──────────── AppContext（api/context.py，唯一组合根）────────────┘
                          │
   ┌──────────────────────┼──────────────────────────────────────┐
   │                      │                                      │
 planner/            studio/（计划工作室）                  scheduler/（执行）
 DatasetRequest      DownloadPlan 版本/校验/确认            DefaultTaskScheduler
   → AcquisitionPlan  Conversation（AI + 工具）               → TaskExecutor
                      ProviderStore / secrets                → TransportPool
                                                             → IntegrityChecker
   manifest/（SQLite WAL，schema v3，13 张表）   storage/（staging→raw 原子提交）
```

### 1.1 数据模型实体关系（实际存在）

```
requests ──1:N──> tasks ──1:N──> files ──1:N──> integrity_reports
   │                 │
   │                 └──1:N──> transfer_logs（事件，只追加）
   │
   └── extensions["rdh.plan_id"] ──> studio_plans ──1:N──> studio_plan_versions
                                          │
                                          └──1:N──> studio_jobs ──> tasks（经 acquisition plan_id）
                                          └──1:N──> studio_storage_targets
```

关键点（`studio/bridge.py:76`）：`DatasetRequest.request_id = f"{plan_id}-v{version}"`，
并在 `extensions["rdh.plan_id"]` 里保存来源计划。**这就是用户级视图的可用连接键**，
不需要改动任何表结构。

### 1.2 下载与验证流程（引擎层，实际）

`TaskExecutor.execute()`（`scheduler/worker.py:102`）：
`RUNNING → transfer_outcome → VERIFYING → IntegrityChecker.check → commit_staging → COMPLETED`；
校验不通过 → `QUARANTINED` + 产物进隔离区 + `IntegrityReport` 落库。

**结论**：需求 §2.2 的"下载完成自动触发验证"**已经实现**，且 `IntegrityStatus.UNKNOWN`
不等于通过（`core/models.py:685` `permits_completion`）。缺口只在**呈现与再验证**。

`IntegrityChecker` 六层链（`integrity/checker.py`）：可读 / 非空 / 大小 / 截断 /
校验和 / 格式 / NetCDF 结构 / 变量 / 时间覆盖 / 元数据一致性；
科学检查的期望值来自**请求契约**（`_expected_metadata_for`，`worker.py:658`），不是远端自述。
→ 需求 §2.4 的验证器**保留即可**，无需重写。

### 1.3 数据源执行模型（实际）

* `sources/`：`NCARAdapter`（GDEX + THREDDS NCSS）、CDS 适配器（`sources/cds.py`）、GEE **未实现**。
* `DefaultTaskScheduler.run()`：`workers` 个线程，**全部共享**；`claim_tasks(per_source_limit=N)`
  在写事务里统计同源 `RUNNING` 数（`manifest/repository.py:348`）。
* 每条计划跑一个 `threading.Thread`（`api/runner.py:138`），线程内 `build_scheduler(...).run(plan_id=...)`。

**真实故障传播路径（逐条对照需求 §3.4）**：

| 场景 | 当前是否隔离 | 证据 |
|---|---|---|
| CDS 限流不影响 NCAR | ❌ | 共享线程池；CDS 任务在 `RUNNING` 里做 read 超时等待时占用线程 |
| NCAR 连接失败不影响 GEE | ❌ | 同上 |
| GEE 排队不占 NCAR worker | ⚠️ 仅部分 | `per_source_limit` 让同源在途数受限，但线程仍被同源任务占用 |
| 单源退避不阻塞其他源 | ✅ | `RETRY_WAIT` 会把线程释放回池（`scheduler.py:413` 领不到就退出） |
| 单源暂停不影响其他源 | ❌ | 没有按源暂停，只有按任务 `PAUSE` |
| 单源代理错误不影响其他源 | ❌ | 代理全局（`network/proxy.py`），且**未注入传输层**（第二轮遗留） |
| 单源认证失败不导致全局失败 | ✅ | 认证失败表现为该任务 `FAILED`，不进 `except` 全局 |
| 单源重试不无限占线程 | ✅ | 退避把线程释放 |
| 单源故障不触发他源重试 | ✅ | 重试按任务而非按源 |
| 独立吞吐/失败率/Worker/队列统计 | ❌ | 只有全局 `download_snapshot`，没有按源指标 |

→ **这是唯一的架构级缺陷**：需要按数据源切分执行域（队列 / Worker / 并发额度 / 熔断 /
健康状态 / 指标 / 暂停恢复 / 代理）。

### 1.4 存储模型（实际）

* `StorageConfig`（`config/models.py:119`）只读；根目录来自 `defaults.yaml`，或在启动时 `--root` 覆盖。
* 计划级覆盖已存在：`StoragePlan.root`，确认时冻结进版本快照（`studio/service.py:190`）。
* `probe_storage()`（`studio/validator.py:55`）返回 `(bool, str)`，**没有结构化状态码**。
* `/api/storage/validate` 不透传 `create`，也不区分"不存在 / 只读 / 无权限 / 空间不足 / 盘未挂载"。
* 迁移已实现：`storage/migration.py:153 migrate_request`（dry-run + 复制后重算 sha256）。
* 前端 `StorageView.vue` 只有：根路径只读展示、路径探测输入框、迁移表单。

**结论**：存储的**底层能力有**，缺的是"用户可控"的那一层——全局默认值可改、结构化校验、
浏览目录、按计划覆盖的入口。

### 1.5 诊断模型（实际）

* 后端能力齐全：`benchmark/service.py`（真实 DNS/TCP/TLS/TTFB/吞吐）、`network/proxy.py`（系统代理读取 + 真实探活）、`api/source_setup.py`（连通性探测）。
* AI 工具白名单 `api/toolbox.py:51`：12 个工具，只读为主 + `propose_action`。
* 前端 `BenchmarkView.vue` 是独立页面，导航名"高级诊断"。

**结论**：诊断**后端不缺**，缺的是"AI 能调用"和"不要独立页面"。

### 1.6 现有测试

* `tests/` 下 30 个目录/文件，覆盖 contracts、state machine、scheduler、integrity、storage、
  studio、api、benchmark、network、mcp。
* 默认套件 `-m 'not network'`；外网测试需 `pytest -m network`。
* 第二轮文档 `docs/rdh2/audit.md` 记录：1820 passed / 30 deselected / exit 0。

---

## 2. 五个问题的根因

### 2.1 下载中心任务不可读

| 事实 | 位置 |
|---|---|
| `/api/downloads/tasks` 返回 `task_id / file_name / source_id / state` | `api/views.py:128` |
| `task_id` 形如 `task-<hash>`，`file_name` 是远端文件名 | `planner/planner.py` 生成 |
| 前端一列表格直接渲染，无分组、无标题、无进度、无验证结论 | `DownloadsView.vue:130` |
| 没有"用户任务"概念：一个 `DownloadPlan` 可能对应几十个文件级 task | `studio/bridge.py` + `planner` |

根因：**缺少聚合层**。数据（`rdh.plan_id` / `rdh.plan_version` / `studio_plans.title`）
全部已经在库里，只需新增一个只读 View Model，不需要改表。

### 2.2 验证独立成页

根因：验证结论只存在 `integrity_reports` 表，前端没有把它 join 进任务视图；
且没有"对已落盘文件重新验证"的服务（`IntegrityChecker.check_path` 存在但只被 recovery 用）。

### 2.3 数据源不隔离

见 §1.3。根因是 **`run()` 的 worker 线程池是全局单例**，数据源只是领取时的过滤条件。

### 2.4 存储不可控

见 §1.4。根因：全局默认值只从 YAML 读，且没有"用户可改"的持久化入口。

### 2.5 诊断不归 AI

见 §1.5。根因：工具白名单没覆盖排障场景，UI 另起了一个页面。

---

## 3. 改造方案（最小风险）

### 3.1 Task View 与底层任务的关系

新增 `api/task_view.py`（只读聚合，**不改表、不改 Job/Request 关系**）：

* 分组键：`requests.extensions["rdh.plan_id"]`，缺失时退回 `tasks.plan_id`。
* 标题自动生成：`<产品> · <变量/主题> · <时间范围>`；计划原题保留为 `subtitle`。
* 派生状态（不落库）：`PLANNED / RUNNING / PAUSED / COMPLETED / COMPLETED_WITH_ISSUES / FAILED / CANCELLED`。
* 派生指标：文件完成数 / 总数、字节、实测速度（`transfer_logs.bytes_flushed` 时间窗）、
  数据源集合、验证汇总、重试次数、创建/完成时间。
* 明细：`GET /api/downloads/views/{view_id}` 展开到 request / worker / 事件 / 文件级校验。

向后兼容：`/api/downloads/tasks`、`/api/downloads/snapshot`、`/ws/downloads` 全部保留且语义不变
（WS 帧追加 `views` 字段，旧字段不动）。

### 3.2 验证整合

* 任务卡片/详情直接展示 `IntegritySummary`（passed / failed / skipped / unknown 计数 + 结论文案）。
* 新增"重新验证"服务 `integrity/revalidation.py::RevalidationService`：对已落盘文件重跑
  `check_path`，**追加**新 `IntegrityReport`（`checker_id="revalidation-v1"`），不删旧记录。
* 新增"重试失败文件"：`FAILED` / 部分 `QUARANTINED` 任务重新入队（受状态机约束）。
* 删除独立"验证报告"导航页；`/api/validation/{request_id}` 保留（MCP / 外部 Agent 用）。

### 3.3 数据源隔离边界

新增 `scheduler/source_isolation.py`：

| 共享 | 隔离 |
|---|---|
| SQLite、事件表、`TaskExecutor` 逻辑、存储后端、IntegrityChecker | 线程池、队列领取过滤、并发额度、熔断器、健康状态、暂停开关、代理实例、指标 |

* 每个数据源一个 `SourceExecutionDomain`：`workers_per_source` 个线程，`claim_tasks(source_id=...)`。
* `CircuitBreaker`：连续失败 N 次 → OPEN（该源停止领取，其他源继续）；冷却后半开。
* `paused` 持久化到新表 `source_runtime`（重启后仍生效）。
* 指标：吞吐、失败率、活跃 worker、等待任务、限流次数、最近错误 —— 进程内注册表 + API 暴露。
* 不重复创建应用/数据库/全局服务；只在 `ExecutionManager` 里换装配。

### 3.4 存储

* 新增 `storage/settings.py`：`<ai_home>/storage.json`（0600）保存用户选择的默认根；
  优先级 `任务覆盖 > 项目 > 全局(settings.json) > defaults.yaml`。
* 结构化探测：返回 `status ∈ {VALID, NOT_EXISTS, CREATED, READ_ONLY, PERMISSION_DENIED, INSUFFICIENT_SPACE, INVALID_PATH, STORAGE_UNAVAILABLE}` + `free_bytes` + `mount`。
* 目录浏览：`GET /api/storage/browse`（真实读文件系统，不是模拟选择器）。
* 修改全局根**不移动历史数据**，只对新计划生效（现有 `handle.storage_root` 来自已确认计划快照，天然满足）。

### 3.5 AI 诊断

* 工具白名单从 12 → 26：新增 source metrics / queue / worker、failed files、task errors、
  test_all_sources、benchmark_source_download、storage status / space、`diagnose_*` 五类。
* 有副作用的动作一律走 `propose_action` → 审批卡片（retry_failed_downloads / pause_source /
  resume_source / set_storage_root / delete_task_record）。
* 删除"高级诊断"导航；能力并入 AI 助手。

### 3.6 导航

`首页 / AI 助手 / 下载中心 / 数据源 / 设置`，其中：
计划列表并入下载中心（"计划"分段），存储与代理并入设置，验证并入任务详情，诊断并入 AI 助手。

### 3.7 数据库迁移

新增 **v4**（纯增量、旧库可直接升）：

```sql
ALTER TABLE tasks ADD COLUMN archived_at TEXT;      -- 移除记录（软删除，可恢复）
CREATE INDEX idx_tasks_archived ON tasks(archived_at);
ALTER TABLE files ADD COLUMN deleted_at TEXT;       -- 清理文件（保留记录）
CREATE TABLE source_runtime (...);                  -- 按源暂停 / 健康 / 计数快照
```

不删表、不改列类型、不改既有索引；`MIGRATIONS` 追加尾部（v1–v3 不动）。

---

## 4. 修改文件清单（计划）

| 区域 | 文件 | 作用 |
|---|---|---|
| 迁移 | `manifest/schema.py` | v4 |
| 仓储 | `manifest/repository.py` | `claim_tasks(source_id=)`、归档、清理、`source_runtime` |
| 视图 | **`api/task_view.py`（新）** | 用户级任务聚合 |
| 校验 | **`integrity/revalidation.py`（新）** | 重新验证 + 失败文件重试 |
| 隔离 | **`scheduler/source_isolation.py`（新）** | 按源执行域 |
| 存储 | **`storage/settings.py`（新）**、`storage/probe.py` | 全局根持久化、结构化探测 |
| AI | `api/toolbox.py`、`api/approvals.py` | 诊断工具 + 副作用审批 |
| API | `api/routes_core.py`、`api/routes_studio.py`、`api/views.py`、`api/ws.py`、`api/schemas.py` | 新端点 |
| 执行 | `api/runner.py`、`api/context.py` | 换用隔离执行器、存储根解析 |
| 前端 | `App.vue`、`router.ts`、`DownloadsView.vue`、**`TaskDetailView.vue`（新）**、`SettingsView.vue`（新）、`SourcesView.vue`、`PlanningView.vue`、`DashboardView.vue`、`api.ts`、`types.ts` | 导航与页面 |
| 删除 | `views/ValidationView.vue`、`views/BenchmarkView.vue`、`views/PlansView.vue`（并入下载中心） | 去冗余入口 |
| 测试 | `tests/unit/test_api/test_task_view.py` 等 | 见 §6 |

## 5. 风险

| 风险 | 缓解 |
|---|---|
| 改 `claim_tasks` 签名影响既有测试 | 新参数带默认值 `None`，行为不变 |
| 按源线程池使线程数上升 | `workers_per_source` 默认取 `min(per_source_limit, 2)`，上限受 `scheduler.max_workers` 约束 |
| 存储根改成运行时可写 | 写入 0600 JSON + 原子替换；仅在 `ai_home` 内，不碰 `defaults.yaml` |
| 软删除语义被误解 | 界面文案区分"移除记录（可恢复）"与"清理文件（不可恢复）" |
| 前端删页导致路由 404 | 保留 `/plans/:id` 等深链接重定向 |

---

## 6. 实施结果（本轮落地）

| 编号 | 问题 | 结论 | 证据 |
|---|---|---|---|
| 1 | 下载中心不可读 | **已解决** | `api/task_view.py` 聚合层；`/api/downloads/views`；前端 `DownloadsView.vue` + `TaskDetailView.vue` |
| 2 | 验证是独立页 | **已解决** | 验证结论并入视图（`integrity` 字段）；`integrity/revalidation.py`；导航页移除，`/validation` 重定向到下载中心 |
| 3 | 数据源互相影响 | **已解决（架构级）** | `scheduler/source_isolation.py`；`claim_tasks(source_id=)`；`source_runtime` 表；6 项真实隔离测试 |
| 4 | 存储位置不可控 | **已解决** | `storage/settings.py`；`/api/storage/{settings,probe,browse,create-dir,preview}`；前端「设置 → 存储」 |
| 5 | 诊断不归 AI | **已解决** | 工具白名单 12 → 26；8 个审批动作；`BenchmarkView.vue` 删除，`/benchmark` 重定向到设置 |

### 6.1 与原始判断的偏差（诚实记录）

* **第 2 项原判断偏保守**：审计时已确认引擎侧自动验证早已存在，本轮实际只做了
  "聚合呈现 + 再验证 + 重试派生"，没有重写 `IntegrityChecker`。
* **原计划「删除任务记录」改为软删除**：硬删除会破坏 `tasks → files → integrity_reports`
  的审计链（违反 §7）。落地为 `archived_at`（可恢复）+ `deleted_at`（文件字节清理），
  两个动作在界面与 API 上分开。
* **「原生目录选择器」不适用**：纯浏览器应用无法打开系统对话框（第二轮已记录）。
  落地为后端真实 `scandir` 的一级目录浏览 + 手动粘贴绝对路径，两者都是真实操作，
  不存在模拟选择器。

### 6.2 关键文件

| 文件 | 作用 |
|---|---|
| `src/researchdatahub/api/task_view.py` | 用户级任务聚合与详情（只读，不建表） |
| `src/researchdatahub/api/downloads_service.py` | 重新验证 / 重试失败 / 移除记录 / 清理文件（含存储根白名单） |
| `src/researchdatahub/api/source_status.py` | 按源的暂停 / 健康 / 熔断 / 指标 / 队列 |
| `src/researchdatahub/scheduler/source_isolation.py` | 按数据源切分执行域（线程、并发、限流、熔断、退避续跑） |
| `src/researchdatahub/integrity/revalidation.py` | 重新验证（追加报告）+ 失败任务派生重试 |
| `src/researchdatahub/storage/settings.py` | 用户数据根持久化、结构化路径体检、目录浏览/创建、结构预览 |
| `src/researchdatahub/manifest/schema.py` | 迁移 v4（`archived_at` / `deleted_at` / `source_runtime`） |
| `src/researchdatahub/manifest/repository.py` | `claim_tasks(source_id=)`、归档、清理标记、按源运行时状态 |
| `src/researchdatahub/api/toolbox.py` | 26 个 AI 工具（含 5 个 `diagnose_*`） |
| `src/researchdatahub/api/runner.py` | 作业改用隔离执行器；`resume` / `resume_for_source` |
| `src/researchdatahub/transfer/http.py` | `proxy` 参数（按源注入） |
| `frontend/src/views/DownloadsView.vue` | 任务卡片、搜索/筛选/排序/分组、批量操作 |
| `frontend/src/views/TaskDetailView.vue` | 结论、需求、计划、存储、文件、异常、事件、底层任务（折叠） |
| `frontend/src/views/SettingsView.vue` | AI 服务 / 存储 / 网络 / 高级 四个分区 |
| `frontend/src/views/SourcesView.vue` | 按源隔离状态与独立启停 |
| `frontend/src/{App.vue,router.ts}` | 五项导航与旧路径重定向 |

### 6.3 删除的文件

`frontend/src/views/ValidationView.vue`、`BenchmarkView.vue`、`PlansView.vue`、
`StorageView.vue` —— 能力已并入下载中心 / 设置 / AI 助手，路径保留重定向。
