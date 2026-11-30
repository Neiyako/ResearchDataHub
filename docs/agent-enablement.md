# Agent Enablement System

> 目标：让任何兼容 Agent 用一次 Bootstrap 理解 RDH，复用科学知识，并受 RDH Core 的确定性策略约束；Agent 的生死不影响下载任务。

## 1. 状态总览

| 能力 | 状态 | 证据 |
|---|---|---|
| 仓库审计（main / feature / worktree 差异） | **PASS** | `docs/reports/agent-enablement-audit.md` |
| Bootstrap / Manifest / 版本矩阵 | **PASS** | 3 个 MCP 工具 + CLI + REST；`tests/unit/test_mcp/test_agent_enablement.py` |
| Skills Registry（8 个规范 Skill） | **PASS** | `scripts/check_skills_frontmatter.py --check-tools` → 8/8，40 tools |
| Profile Registry（含 ERA5 云水内置示例） | **PASS** | `tests/unit/test_profiles`、`tests/unit/test_policy` |
| Policy Engine（硬约束在 Core 强制） | **PASS** | MCP create/submit、Studio validate/confirm/job、CLI plan/task |
| 高层 MCP 工具（18 → 40） | **PASS** | `tools/list` 40，handler 集合一致 |
| CLI / REST 共用 service | **PASS** | `rdh agent/profile/policy`；`/api/agent|profiles|policies|research` |
| GUI（Agent 集成页） | **PASS** | `npm run build` 成功；浏览器实测无 console 错误 |
| DBAS 登记 | **PARTIAL** | 复用既有 `integrations/`；Skill 与 API 已就绪；真实 DBAS 导入 **NOT_RUN** |
| 外部客户端真实连接（Claude/Codex/OpenCode/DSH） | **NOT_VERIFIED** | 本构建未做真实连接测试 |
| 真实外网下载 | **NOT_RUN** | 测试只使用本地 HTTP fixture，不使用真实凭证 |

`PARTIAL` / `NOT_VERIFIED` / `NOT_RUN` 都不是 `PASS`；不要把“接口存在”读成“真实链路已验证”。

## 2. 包与分层

```text
Agent 客户端（Claude Code / Codex / OpenCode / DSH / HTTP）
        │
        ▼
接口层：interfaces/mcp（stdio） · api（FastAPI /api） · cli（Typer）
        │
        ▼
知识/治理：enablement · profiles · policy
        │
        ▼
Core：planner · scheduler · routing · sources · transfer · integrity · manifest · storage
        │
        ▼
Studio：计划校验/确认/作业 · DBAS 集成 · 前端
```

新增包（不重写下载器）：

| 包 | 职责 |
|---|---|
| `researchdatahub.enablement` | Bootstrap、Manifest、版本矩阵、Skills 读取、环境快照、兼容矩阵、权威说明 |
| `researchdatahub.profiles` | Profile 模型、文件存储、搜索/版本/校验、自然语言需求解析（变量/区域） |
| `researchdatahub.policy` | Policy 模型、注册表（内置 + 用户覆盖）、求值引擎、适配器与强制 |

> 现有 `researchdatahub.agent` 是 Studio 内置聊天 Agent 的 turn/step 运行时，**不是**外部 Enablement 层；两者互不依赖。

## 3. 怎么用

### 3.1 MCP（推荐入口）

```bash
rdh-mcp --root ~/.rdh
```

新连接先调用：

```text
rdh_agent_bootstrap()                 # 紧凑初始化
rdh_agent_instructions(level="compact")
rdh_agent_skills_list()
rdh_agent_skills_get(name="rdh-research-intake")
```

工具分组：

| 组 | 工具 |
|---|---|
| Agent | `rdh_agent_bootstrap` `manifest` `instructions` `skills_list` `skills_get` `environment` `compatibility` `health` |
| Profile | `rdh_profile_search` `inspect` `create` `update` `validate` `version` |
| Research | `rdh_research_resolve` `validate` `inspect` `update` |
| Policy | `rdh_policy_list` `inspect` `evaluate` |
| Plan | `rdh_plan_validate`（预检，不落库） + 原有 `create_execution_plan` / `submit_acquisition` |
| 原有 | 数据集、估算、任务、校验、清单等 18 个工具保持兼容 |

MCP 工具名使用 snake_case（协议对工具名的兼容性更稳）；逻辑点号名见 `rdh_agent_manifest` 的 `tools.logical_names`。

### 3.2 CLI

```bash
rdh agent bootstrap --root ~/.rdh
rdh agent health
rdh agent skills
rdh profile list --query "云水"
rdh profile show era5-cloud-water
rdh policy list --source ncar
rdh policy evaluate --source ncar --dataset era5-pressure-levels \
  --variables clwc --level-count 37 --window-hours 24 --concurrency 8 --probe-size
rdh policy validate-plan <plan_id>
```

### 3.3 REST

`rdh-api --port 8765`（默认仅回环，外部请求需 `X-RDH-Key`）：

```text
GET  /api/agent/bootstrap | manifest | instructions | skills | skills/{name}
GET  /api/agent/environment | compatibility | health
GET  /api/profiles?q=...   POST /api/profiles
GET  /api/profiles/{id}    PUT  /api/profiles/{id}
POST /api/profiles/{id}/validate   GET /api/profiles/{id}/versions
GET  /api/policies         GET  /api/policies/{id}      POST /api/policies/evaluate
GET  /api/plans/{plan_id}/policy
POST /api/research/resolve | /api/research/validate
```

### 3.4 GUI

前端新增 `/system`（侧栏“Agent 集成”）：展示版本/安装形态、schema、数据源、Skills、Profiles、Policies、就绪度与下一步动作。构建：

```bash
cd frontend && npm install && npm run build
```

## 4. Bootstrap 与版本

`rdh.agent.bootstrap` 返回（示意，实际值来自运行时）：

```json
{
  "bootstrap_version": "1",
  "versions": {"rdh": "1.2.1", "api": "v1", "bootstrap": "1",
               "profile_schema": "1", "policy_schema": "1", "skills_package": "1"},
  "runtime": {"status": "healthy", "install_mode": "worktree",
              "package_path": ".../src/researchdatahub/__init__.py",
              "task_engine": "available", "task_engine_running": "unknown"},
  "agent": {"instructions_version": "1", "skills": ["rdh-core", "..."],
            "tool_groups": {"agent": 8, "profile": 6, "policy": 3}},
  "knowledge": {"profiles_available": 1, "policies_version": "4840ca…"},
  "environment": {"database_ready": true, "schema_version": 5,
                  "storage_writable": true, "sources_configured": 1},
  "warnings": ["profile 'era5-cloud-water' is draft; ..."],
  "next_actions": [{"action": "read_instructions", "tool": "rdh_agent_instructions"}]
}
```

**版本纪律**：`install_mode` 明确区分 `worktree` / `source-checkout` / `site-packages`。真实事故中 Agent 按 worktree 源码推断，实际 CLI 跑的是安装版，导致拆分粒度与 probe 判断全错；Bootstrap 先暴露这个差异。

## 5. Scientific Profiles

存储：

- 内置：`src/researchdatahub/profiles/builtin/*.yaml`（随包）；
- 用户：`<ai_home>/profiles/<profile_id>.v<version>.yaml`（同版本用户优先）。

字段按规格覆盖 dataset / variables / temporal / spatial / vertical / format / acquisition / policy refs，并增加：

- `provenance`：`USER_CONFIRMED` / `PROJECT_INHERITED` / `DATASET_METADATA` / `OFFICIAL_DOCUMENTATION` / `OBSERVED_IN_EXECUTION` / `AGENT_PROPOSED` / `UNKNOWN`；
- `verification_status`：`draft` / `validated` / `verified` / `deprecated` / `superseded`；
- 模型硬约束：`VERIFIED` 必须带 `last_verified_at`，防止“创建即验证”。

优先级（高→低）：当前任务显式指令 → 用户确认的任务设置 → 用户确认的项目 Profile → 已验证数据集 Profile → 官方元数据 → Agent 提议 → 未知。多 Profile 同分时不自动择一，返回 `ambiguous` + 候选。

内置示例 `era5-cloud-water.v1.yaml`：4 个云水变量（clwc/ciwc/crwc/cswc）、青藏高原研究区域 25–40°N / 70–105°E、hourly、37 压力层、NCAR→CDS。状态为 **draft**，`variables` 来源 `AGENT_PROPOSED`；`rdh_research_resolve` 会原样返回这些警告。

## 6. Policy Engine

### 6.1 硬/软分离

- `hard`：违规即阻止落库/确认/提交；
- `soft`：只产生 advisory；允许用户知情覆盖。

内置策略（`src/researchdatahub/policy/builtin/`）：

| policy | scope | 硬约束 | 证据 |
|---|---|---|---|
| `global-defaults` | global | 单计划 ≤500 任务；禁止尺寸探测 | planner 默认、NCAR 实测 |
| `ncar-era5-pressure-levels` | dataset/source | 并发 ≤2；单请求窗口 ≤6h；在途 ≤2；禁止 probe/HEAD | NCAR NCSS 实测 2026-11-30 |
| `cds-era5-pressure-levels` | dataset/source | 并发 ≤2；单请求 ≤5328 场；窗口 ≤144h；禁止 probe | CDS 403 cost limits 实测 |
| `ncar-source-defaults` | source | 并发 ≤2 | 实测 |
| `cds-source-defaults` | source | 并发 ≤2 | 实测 |

未实现的声明（如 `rate_limit_per_minute`）放在 `soft` 并标记 `enforced: false`，不伪装成硬限制。

### 6.2 强制点（不依赖 Agent 自觉）

| 入口 | 强制点 |
|---|---|
| MCP | `create_execution_plan` 在落库/发令牌前调用 `create_plan(policy_guard=...)`；`submit_acquisition` 在消费令牌前再次求值（含跨计划在途任务聚合） |
| Studio/API | `validate_plan` 追加 `policy_violation`（ERROR）/`policy_advisory`（WARNING）；`confirm` 再次校验；`create_job` 再次求值 |
| CLI | `rdh plan create` 传 guard；`rdh task run` 在 submit 前求值 |

违规返回结构化 `violations`（`policy_id` / `field` / `requested` / `allowed` / `reason` / `source`）与 `registry_version`，不产生任何副作用。

### 6.3 用户覆盖

在 `<ai_home>/policies/` 放同 `policy_id` 的更高版本 YAML 即可覆盖内置值；`status: disabled` 可停用某条策略。注册表指纹 `registry_version` 是有效策略内容的 sha256 前 16 位，写入错误信封与审计。

## 7. Skills

规范源只有仓库根 `skills/`；wheel 通过 hatch `force-include` 打包为 `researchdatahub/_skills`。安装脚本管理 8 个：

```text
data-discovery  environment-setup  data-acquisition  data-validation
rdh-core  rdh-research-intake  rdh-task-handoff  rdh-dbas-integration
```

`rdh-core` 是强制入口；`rdh-research-intake` 内置**变量别名表**与**区域经纬度表**：

- “云水”→`clwc/ciwc/crwc/cswc`；“2 米温度”→`t2m`；“降水”→`tp`；“10 米风”→`u10/v10`；
- “青藏高原研究区域”→25–40°N / 70–105°E（USER_CONFIRMED）；“中国”“东亚”等标注为“常用近似”，涉及科研结论时必须让用户确认；
- 表里没有的变量/区域 → 调用 `rdh_research_resolve` / `rdh_profile_search`，仍无结果就问用户，**禁止猜**。

加载策略见 `rdh_agent_manifest().skills.loading_guide`；不要一次加载全部 Skill。

## 8. 安全

- Bootstrap/Manifest 不返回凭证值，只返回凭证**名称**；`inspect_environment` 只报告 DBAS 配置存在性，不读内容。
- MCP 错误信封对 `token/secret/password/api_key/...` 键名做递归脱敏。
- 本地 API 默认只监听回环；外部请求需 `X-RDH-Key`；非回环需显式 `--allow-remote`。
- 审批令牌一次性、绑定计划指纹；策略违规在任何副作用之前终止。
- Skills 明确禁止输出凭据，禁止把密钥写进聊天/日志。

## 9. 兼容性

`rdh_agent_compatibility()` 给出矩阵。当前证据等级：

| 客户端 | MCP | Skills | 自动配置 | 真实连接 |
|---|---|---|---|---|
| Claude Code | DOCUMENTED (stdio) | SUPPORTED | SUPPORTED（安装脚本） | NOT_VERIFIED |
| Codex | DOCUMENTED (stdio) | SUPPORTED | SUPPORTED（安装脚本） | NOT_VERIFIED |
| OpenCode | DOCUMENTED (stdio) | NOT_VERIFIED | NOT_SUPPORTED（手工） | NOT_VERIFIED |
| DSH | DOCUMENTED (stdio) | NOT_VERIFIED | NOT_SUPPORTED（手工） | NOT_VERIFIED |

## 10. 测试证据

```bash
# 新增/回归（全部通过）
PYTHONPATH=src .venv/bin/python -m pytest \
  tests/unit/test_mcp tests/unit/test_profiles tests/unit/test_policy \
  tests/unit/test_studio/test_plan_lifecycle.py tests/unit/test_planner -q

# Skills
python scripts/check_skills_frontmatter.py --check-tools   # 8/8 PASS, 40 tools

# 类型/风格
mypy src/researchdatahub/{enablement,profiles,policy} ...
ruff check <changed paths>

# 前端
cd frontend && npm run build    # vue-tsc + vite 成功
```

已知**既有**失败（不是本次引入，主工作区同样复现）：

- `tests/unit/test_sources/test_ncar.py` 2 个 NCSS 用例：与未提交的 `sources/ncar.py` 改动不一致；
- `tests/unit/test_api/test_task_view.py::test_title_prefers_product_variables_and_years`：实现已改为“2010年1月-2012年12月数据…”，测试仍期待旧格式；
- 测试文件名冲突：`tests/unit/test_api/test_source_isolation.py` 与 `tests/unit/test_scheduler/test_source_isolation.py` 同名，pytest 默认模式无法同时收集（建议重命名其中一个）。

## 11. 迁移与回滚

- **数据库**：本升级未新增迁移，schema 仍为 v5；无需迁移。
- **新数据**：Profiles / Policies 是文件，位于 `<ai_home>/profiles`、`<ai_home>/policies`；删除目录即回滚用户数据。
- **代码回滚**：本工作分支包含 `feat/rdh2-local-workbench` 的合并 + enablement 提交；回滚 enablement 提交即可，下载器/Studio 不受影响。
- **策略回滚**：写入同 `policy_id` 的更高版本覆盖，或 `status: disabled`；不要直接改内置 YAML（会被升级覆盖）。
- **前端**：`frontend/dist` 可随时 `npm run build` 重建；`node_modules` 已被 gitignore。

## 12. 已知限制

- 外部客户端的真实连接未验证（只有文档与仓库内脚本证据）；
- 真实 NCAR/CDS 下载未在本次测试中执行（无凭证/避免外网波动）；
- DBAS 真实导入未执行；
- Studio 的 `create_job` 与 MCP 的 `submit_acquisition` 是两条执行路径，策略求值共享但计划模型不同（`DownloadPlan` vs `AcquisitionPlan`）；
- Profile 内置示例仍是 `draft`，使用前应核对当前 ERA5 元数据。
