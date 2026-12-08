# Agent Enablement 升级：仓库审计与实施报告

日期：2026-11-30
基线：`feat/rdh2-local-workbench`（含工作区未提交改动）
实施分支：`claude/rdh-agent-enablement-b51e4d`（已合并该 feature 分支）

## 1. 审计基线（为什么必须先对齐版本）

| 引用 | 提交 | 说明 |
|---|---|---|
| `main` | `cf929f9` | v1.2.1；本会话最初 worktree 的祖先 |
| 会话 worktree | `ae78d54` | 从 main 切出，**早于** feature 分支 |
| 真实工作区 | `feat/rdh2-local-workbench` @ `d9d76f0` | 领先 main **14 个提交 / 313 个文件**；另有 **37 个未提交文件** |

证据：

```bash
git -C /Users/apple/Desktop/ResearchDataHub rev-list --count main..feat/rdh2-local-workbench   # 14
git -C /Users/apple/Desktop/ResearchDataHub diff --name-only main..feat/rdh2-local-workbench | wc -l  # 313
git -C /Users/apple/Desktop/ResearchDataHub status --short | wc -l  # 37
```

结论：历史改动**没有合并回 main**；真实产品在 feature 分支。若在旧 worktree 上实现，会与真实产品的 `researchdatahub.agent` 包名冲突，且看不到 Studio/API/DBAS。因此本实施先把 feature 分支合并进会话 worktree，并把工作区未提交的 32 个修改 + 5 个新增文件按当前内容同步进来（原主工作区未被修改）。

## 2. 现有模块清单

| 模块 | 位置 | 职责 | 迁移 |
|---|---|---|---|
| CLI | `src/researchdatahub/cli/` | Typer；version/config/source/db/request/plan/task/file/report | 扩展 `agent/profile/policy` |
| MCP | `src/researchdatahub/interfaces/mcp/` | 18 工具，stdio，`{ok,data,error,meta}` 信封 | 扩展到 40 工具 |
| REST | `src/researchdatahub/api/` | FastAPI，`rdh-api` 8765，本地 API Key | 新增 `/api/agent|profiles|policies|research` |
| Studio | `src/researchdatahub/studio/` | `DownloadPlan` 校验/确认/版本/作业 | 校验追加 Policy findings |
| 前端 | `frontend/` | Vue 3 + Vite + Pinia；仅 Downloads | 新增 `/system` Agent 集成页 |
| 规划 | `src/researchdatahub/planner/` | `create_plan`、拆分、估算 | 增加 `plan_preview` 与 `policy_guard` |
| 调度 | `src/researchdatahub/scheduler/` | 线程 worker、租约、恢复 | 未改 |
| 路由 | `src/researchdatahub/routing/` | Route Intelligence、qualification | 未改 |
| 数据源 | `src/researchdatahub/sources/` | NCAR/CDS/GEE 适配器 | 未改 |
| Manifest | `src/researchdatahub/manifest/` | SQLite schema **v5**、任务/计划/DBAS 表 | 未改（无迁移） |
| DBAS | `src/researchdatahub/integrations/` | 导出/发送/重试/同步、`dbas_imports` | 复用 |
| 聊天 Agent | `src/researchdatahub/agent/` | Studio 内置 turn/step 运行时 | 与本次 Enablement 分离 |

## 3. 审计发现（实施前）

1. **两套规则源**：MCP instructions 只描述四步主线；`skills/data-acquisition` 强制先做 route discovery/qualification。Agent 可能只读前者而跳过资格校验。
2. **声明未执行**：`concurrency.per_source_limit=2`、`rate_limit_per_minute`（NCAR 30 / CDS 60）在配置里声明，但代码没有执行点。
3. **并发口径不一致**：`scheduler.max_workers` 默认 4，运行时被 `DEFAULT_WORKER_LIMIT=2` 封顶。
4. **经验只存在于文本**：NCAR 6h/8MB/并发 2、CDS 5328 场/0.19GB 只写在 Skill 与 MCP instructions，Core 不强制。
5. **入口装配重复**：CLI `_services` 与 MCP `context` 各装配一次；Route 构造两套。
6. **MCP 入队绕过调度器**：`_queue_plan` 直接改状态，不走 `TaskScheduler.submit`（保留现状，未在本次改动）。
7. **版本错配风险**：没有统一的 `install_mode` / schema / 包路径报告；真实事故即由此发生。

## 4. 本次实施

新增：

- `src/researchdatahub/enablement/`：`versions` `runtime` `skills` `environment` `manifest` `bootstrap` `compatibility` `instructions` `service`；
- `src/researchdatahub/profiles/`：`models` `store` `service` `matching` + `builtin/era5-cloud-water.v1.yaml`；
- `src/researchdatahub/policy/`：`models` `registry` `engine` `adapters` `service` + 5 个内置策略；
- MCP：`tools/agent_tools.py` `profile_tools.py` `research_tools.py` `policy_tools.py`；`rdh_plan_validate`；
- REST：`api/routes_enablement.py`；
- CLI：`cli/agent_cmd.py` `profile_cmd.py` `policy_cmd.py`；
- 前端：`views/SystemView.vue` + 路由/导航 + `api.ts`/`types.ts`；
- Skills：`rdh-core` `rdh-research-intake` `rdh-task-handoff` `rdh-dbas-integration`；
- 文档：本报告与 `docs/agent-enablement.md`。

修改（关键强制点）：

- `planner/service.py`：`plan_preview`；`create_plan(policy_guard=...)` 在写库前执行守卫；
- `interfaces/mcp/tools/planning_tools.py`：`create_execution_plan` 传 guard；`submit_acquisition` 在消费令牌前再次求值（含在途任务聚合）；提交返回 `handoff`；
- `studio/validator.py` / `studio/service.py`：校验追加 Policy findings；`confirm` 与 `create_job` 再次求值；
- `cli/plan_cmd.py` / `cli/task_cmd.py`：CLI 路径同样强制；
- `core/errors.py`：`ProfileError` / `PolicyViolationError`；MCP 映射 `profile_error` / `policy_violation`；
- `pyproject.toml`：wheel 打包 `skills/` 为 `researchdatahub/_skills`。

## 5. 测试证据

| 检查 | 命令 | 结果 |
|---|---|---|
| MCP/Studio/Planner 回归 | `pytest tests/unit/test_mcp tests/unit/test_studio/test_plan_lifecycle.py tests/unit/test_planner -q` | 全部通过 |
| Profile/Policy | `pytest tests/unit/test_profiles tests/unit/test_policy -q` | 12 passed |
| 新增 MCP 端到端 | `pytest tests/unit/test_mcp/test_agent_enablement.py -q` | 6 passed |
| Skills | `python scripts/check_skills_frontmatter.py --check-tools` | 8/8 PASS，42 tools |
| ruff | 对新增/修改文件 | All checks passed |
| mypy strict | 新增/修改 32 个源文件 | 0 errors |
| 前端 | `npm run build` | vue-tsc + vite 成功 |
| 浏览器 | 临时 API 8876 + System 页 | 8 Skills / 40 工具 / 1 Profile / 5 Policies / schema 5；无 console 错误 |
| CLI 冒烟 | `rdh db init` → `rdh agent bootstrap` / `profile list` / `policy list` | 输出正常；`install_mode=worktree` |
| REST 冒烟 | `/api/agent/bootstrap`、`health`、`profiles`、`policies`、`research/resolve` | 全部 200 |

## 6. 既有失败（不是本次引入）

在主工作区 `PYTHONPATH=src .venv/bin/python -m pytest <case>` 复现：

1. `tests/unit/test_sources/test_ncar.py::test_ncss_discovery_uses_filelist_and_enforces_response_size`
2. `tests/unit/test_sources/test_ncar.py::test_ncss_discovery_rejects_oversized_subset`
   —— 与未提交的 `sources/ncar.py` 改动不一致（期望 `SourceUnavailableError` 未抛）。
3. `tests/unit/test_api/test_task_view.py::test_title_prefers_product_variables_and_years`
   —— 实现输出“ERA5 2010年1月-2012年12月数据（变量：…）”，测试仍期待旧格式。
4. 测试文件名冲突：`tests/unit/test_api/test_source_isolation.py`（未跟踪）与
   `tests/unit/test_scheduler/test_source_isolation.py` 同名，pytest 默认收集报 import mismatch；建议重命名前者。

另：API 测试默认配置会把 FastAPI 的 `on_event` DeprecationWarning 提升为错误（`filterwarnings` + 模块匹配）；这是既有代码，不是本次改动。验证 API 时使用 `-o filterwarnings='ignore::DeprecationWarning'`。

## 7. 交付物状态

| 交付物 | 状态 |
|---|---|
| 架构审计 / 更新后的架构说明 | PASS（本文件 + `docs/agent-enablement.md`） |
| Bootstrap / Manifest / Capability | PASS |
| Canonical Skills + 安装同步 | PASS（8 个；脚本已更新） |
| Profile Registry + 初始科学 Profile | PASS（内置 ERA5 云水，draft） |
| Policy Registry + Engine | PASS（5 条内置，用户覆盖，Core 强制） |
| 高层 MCP 工具 | PASS（42 个） |
| CLI / REST 兼容 | PASS |
| 任务交接 | PASS（handoff 字段 + `rdh-task-handoff` Skill） |
| GUI | PASS（System 页构建并浏览器验证） |
| DBAS | PARTIAL（复用既有集成；真实导入 NOT_RUN） |
| 外部客户端兼容 | NOT_VERIFIED（无真实连接测试） |
| 真实外网下载 | NOT_RUN |
| 数据库迁移 | 不需要（schema 仍 v5） |
| 回滚文档 | PASS（见 `docs/agent-enablement.md` §11） |

## 8. 回滚

- 代码：回滚 enablement 提交；feature 分支原有功能不受影响。
- 数据：删除 `<ai_home>/profiles`、`<ai_home>/policies` 即移除用户 Profile/Policy；无数据库迁移需要回滚。
- 策略：写同 `policy_id` 更高版本的覆盖文件，或 `status: disabled`；不要改内置 YAML。
