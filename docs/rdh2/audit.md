# RDH 2.0 仓库审计（Stage 0）

> 审计时间：2026-11-29　基线提交：`fa66e45`（分支 `fix/citation-version-mismatch`，工作区干净）
> 审计方法：先跑基线测试，再按模块读源码与既有文档，最后用 grep 验证"声称存在"的能力是否真的存在。
> 本文件只记录**当时可复跑的观察**；不含推测。

---

## 1. 基线事实

| 项 | 值 | 证据 |
|---|---|---|
| Python | 3.13（`.venv`） | `python -V` |
| 测试收集 | **1768 个用例**（默认套件排除 30 个 `network` 标记） | `pytest --collect-only -q` 汇总 |
| 基线结果 | **全部通过，退出码 0** | `python -m pytest -q`（RDH 2.0 改动前） |
| 交付结果 | **1820 passed / 30 deselected / exit 0**；`ruff check src tests` 全绿；`mypy src/researchdatahub` 166 文件 0 错误 | RDH 2.0 完成后复跑 |
| 源码规模 | 约 48k 行 Python / 137 个模块 | `find src -name '*.py' \| xargs wc -l` |
| 静态检查 | `ruff check src tests` 全绿；`mypy --strict` 无错误（改动前基线） | 仓库既有 CI 配置 |
| 前端 | **无** `package.json` / Vue / Vite | `find . -name package.json`（排除工程无关目录）无命中 |
| 本地服务 | **无** FastAPI / uvicorn 依赖或代码 | `grep -r fastapi src pyproject.toml` 无命中 |
| AI / LLM | **无**任何 LLM 依赖或调用 | `grep -rniE 'openai\|anthropic\|llm' src` 无业务命中 |

---

## 2. 现有模块与真实边界

### 2.1 质量可接受、保留不重写

| 模块 | 职责 | 审计结论 |
|---|---|---|
| `core/` | 契约模型（frozen + `extra=forbid`）、异常、12 态任务状态机、17 态需求状态机、8 个 Protocol | 保留；RDH 2.0 只在其上**并列新增**计划契约，不改既有状态机 |
| `config/` | YAML 加载、`env:` 展开、严格校验 | 保留 |
| `manifest/` | SQLite（WAL + 外键 + 单写者 + 租约）、迁移 | 保留；新增 **v3 迁移**（见下） |
| `transfer/` | httpx 流式下载、`.part` 自证续传、S3、CDS API | 保留 |
| `sources/` | CDS、NCAR GDEX 适配器与注册表 | 保留 |
| `routing/` | Discovery → 五态能力 → probe → benchmark → qualification → selection，含经验注册表与工作量策略 | **已覆盖 RDH 2.0 §3.2 的大部分要求**；只在外部补 RoutePolicy（bulk-first / cds-restricted 等）与 UI |
| `planner/` | 需求 → 执行计划（拆分/去重/未满足变量登记） | 保留 |
| `scheduler/` | 原子领取、有界线程池、优先级、退避、心跳、恢复、对账 | 保留；RDH 2.0 的下载引擎**直接复用它** |
| `integrity/` | 六层校验链 | 保留 |
| `storage/` | staging → raw 原子提交、隔离、归档、跨卷 | 保留；新增**迁移**模块 |
| `delivery/` | 交付到用户指定目录（冲突策略） | 保留 |
| `reporting/` | 交付清单与报告 | 保留 |
| `cli/` | `rdh` 命令组 | 保留不动 |
| `interfaces/mcp/` | 18 个 MCP Tool + HMAC 审批令牌 | 保留不动 |
| `providers/`、`environment/`、`network/` | Provider 目录、环境检查、远程 Worker | 保留 |

### 2.2 RDH 2.0 审计发现的**结构性缺口**

| 缺口 | 严重性 | 现状证据 |
|---|---|---|
| 没有本地 Web 服务层 | 🔴 | 无 FastAPI；CLI/MCP 是唯一入口 |
| 没有前端应用 | 🔴 | 无前端工程 |
| 没有 AI 规划层 | 🔴 | 无多轮对话、无结构化计划、无本地计划校验闸门 |
| 没有"可审阅计划"实体 | 🔴 | `manifest.plans` 是**执行计划**（AcquisitionPlan），没有版本快照、人工确认、断言证据分级 |
| 存储路径不能提前规划 | 🟠 | `LocalStorageBackend.expected_original_path()` 固定为 `raw/<dataset>/<file>`，不支持目录/命名模板 |
| 没有用户级存储迁移 | 🟠 | 只能靠人工移动文件，Manifest 不会更新 |
| 没有独立测速模块 | 🟠 | `routing.probe` 只做低字节量探活，结果不持久化、无阶段耗时 |
| Route Policy 只有工作量分档 | 🟠 | 没有 `bulk-first` / `cds-restricted` / `user-pinned` 的显式策略对象 |
| 实时进度 | 🟠 | 只有 CLI 打印，无推送 |

### 2.3 审计中确认**不应**做的事

* 不重写 `scheduler` / `transfer` / `integrity` / `manifest`——它们有 1768 个测试与真实实测记录支撑。
* 不把 AI 引入执行链路——现有执行层完全没有 LLM 依赖，这是优点。
* 不删除 MCP 或 CLI；新服务层只新增入口，不替换旧入口。
* 不把 `routing` 的五态结论压成布尔值——UNKNOWN / NOT_IMPLEMENTED 必须原样保留。

---

## 3. 数据库变更（schema v3）

新增 7 张表，全部为**追加**，不改既有表：

| 表 | 用途 |
|---|---|
| `studio_plans` | 计划当前版本与状态 |
| `studio_plan_versions` | 不可变版本快照（含确认人/确认时间/摘要） |
| `studio_plan_validations` | 每次校验的完整报告（证明"确认前校验过"） |
| `studio_storage_targets` | 每个请求的预分配落盘位置 |
| `studio_jobs` | 一次确认对应的执行作业 |
| `studio_conversations` | 多轮规划对话与草稿 |
| `benchmark_records` | 真实测速历史 |

迁移通过既有 `ManifestConnectionFactory.initialize()` / `rdh db migrate` 幂等执行；**无破坏性 DDL**，回滚策略见架构文档 §6。

---

## 4. 实施计划与实际状态

| 阶段 | 计划 | 实际 |
|---|---|---|
| Stage 0 | 审计 | ✅ 本文件 |
| Stage 1 | 计划契约、校验、存储规划、策略 | ✅ `studio/`、`studio/validator.py`、`studio/storage_planner.py` |
| Stage 2 | 下载引擎 | ✅ 复用既有 `scheduler`；新增作业管理器与预分配目标落库 |
| Stage 3 | 本地 API | ✅ `api/`（FastAPI + WebSocket） |
| Stage 4 | Vue 应用 | ✅ `frontend/`（9 个页面，全部接真实接口） |
| Stage 5 | AI Planning | ✅ Provider 管理、多轮对话、严格 JSON、草案装配、人工确认 |
| Stage 6 | 路线优化 | 🟡 `bulk-first` / `cds-restricted` / `user-pinned` 策略与本地 discovery 已接线；**真实 NCAR/CDS 端到端未重测**（按既有 ADR-0014 与用户指令） |
| Stage 7 | 集成与验收 | ✅ Mock 端到端、WS、迁移、UI 冒烟；真实数据源为 `NOT_RUN`（需凭据） |

逐条验收证据见 [`acceptance.md`](acceptance.md)。
