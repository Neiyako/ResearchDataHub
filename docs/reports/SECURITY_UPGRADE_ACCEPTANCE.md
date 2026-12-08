# RDH 安全与工程升级验收报告

日期：2026-12-08
范围：`Neiyako/ResearchDataHub`，分支 `feat/rdh2-local-workbench` 工作区
方法：先审计后修复；每条安全结论都对应可重跑的命令与落盘证据（`docs/reports/evidence/`）。
本报告不使用评分机构的启发式结论，只列可重复验证的事实。

## 1. 结论

| 维度 | 判定 | 依据 |
| --- | --- | --- |
| MCP 工具发现与协议一致性 | PASS | 真实 stdio `tools/list` 返回 42 个工具、全部带四项布尔注解；`tools/call` 正常/缺参/不存在任务三条路径均返回结构化信封 |
| 凭据泄露面（日志/异常/MCP/REST/SQLite/前端） | PASS | 哨兵值负向测试覆盖六条通道；DB 字节级断言不含环境变量值 |
| 下载安全（SSRF/重定向/续传/完整性/取消/路径） | PASS | 66 条安全负向与回归测试通过；真实本地 HTTP 服务器 + 子进程 agent 端到端通过 |
| Python 测试与静态检查 | PASS | 2328 passed / 0 failed；ruff、format、mypy strict 全绿；覆盖率 77.28%（门槛 75%） |
| 前端检查 | PASS | lint、typecheck、3 条 vitest、生产构建全部通过；dist 已与源码同步 |
| 依赖与密钥扫描 | PASS | pip-audit 无已知漏洞；npm audit 高危/严重为 0；detect-secrets 基线外无命中 |
| GitHub Actions 实跑 | NOT_RUN | 未推送远端，无法取得 Actions 运行结果；本地逐条执行了 workflow 中的命令 |
| 真实数据源在线下载 | NOT_RUN | 约束禁止使用真实生产 Token；仅离线/本地回环验证 |

总判定：**CONDITIONAL_PASS**。条件是两个 NOT_RUN 项需要在推送后由 CI 与有凭据的环境补证；
代码与离线安全结论本身为 PASS。

## 2. 工具清单、注册位置与协议证据

工具总数：**42**。三处事实源一致：

* 目录与 schema：`src/researchdatahub/interfaces/mcp/schemas/catalog.py::TOOL_CATALOG`
* handler 映射：`src/researchdatahub/interfaces/mcp/tools/__init__.py::TOOL_HANDLERS`
* 协议注册：`src/researchdatahub/interfaces/mcp/server.py` 的 `on_list_tools` / `on_call_tool`
  （lowlevel `Server`，SDK 版本 `mcp>=2.3,<3`）

真实协议证据（`docs/reports/evidence/mcp-protocol.log`，独立子进程 + stdio）：

```text
TOOLS_LIST_COUNT 42
ALL_HAVE_ANNOTATIONS True
CALL search_datasets ok= True
CALL get_task_status(missing) ok= False error= not_found
CALL search_datasets(invalid args) ok= False error= invalid_arguments
```

42 个工具名：

```text
cancel_task, check_environment, compare_datasets, create_execution_plan,
estimate_acquisition, get_environment_requirements, get_execution_plan,
get_manifest, get_provider_capabilities, get_route_status, get_task_status,
inspect_dataset, list_workers, rdh_agent_bootstrap, rdh_agent_compatibility,
rdh_agent_environment, rdh_agent_health, rdh_agent_instructions,
rdh_agent_manifest, rdh_agent_skills_get, rdh_agent_skills_list,
rdh_plan_validate, rdh_policy_evaluate, rdh_policy_inspect, rdh_policy_list,
rdh_profile_create, rdh_profile_inspect, rdh_profile_search,
rdh_profile_update, rdh_profile_validate, rdh_profile_version,
rdh_research_inspect, rdh_research_resolve, rdh_research_update,
rdh_research_validate, recall_workspace_memory, remember_workspace_memory,
search_datasets, submit_acquisition, validate_environment, validate_request,
verify_dataset
```

静态清单 `mcp-tools.json` 由 `scripts/export_mcp_tools.py` 生成，`--check` 通过；
`scripts/validate_mcp_tools.py` 校验 schema 闭合、描述完整、注解为真实布尔。

## 3. 注解对照表（协议真值）

| 工具 | 副作用等级 | readOnly | destructive | idempotent | openWorld |
| --- | --- | --- | --- | --- | --- |
| cancel_task | mutates_state | False | True | True | False |
| check_environment | read_only | True | False | True | True |
| compare_datasets | read_only | True | False | True | False |
| create_execution_plan | mutates_state | False | False | False | True |
| estimate_acquisition | computes | True | False | False | True |
| get_environment_requirements | read_only | True | False | True | False |
| get_execution_plan | read_only | True | False | True | False |
| get_manifest | mutates_state | False | False | True | False |
| get_provider_capabilities | read_only | True | False | True | False |
| get_route_status | read_only | True | False | True | True |
| get_task_status | read_only | True | False | True | False |
| inspect_dataset | read_only | True | False | True | False |
| list_workers | read_only | True | False | True | False |
| rdh_agent_bootstrap | read_only | True | False | True | False |
| rdh_agent_compatibility | read_only | True | False | True | False |
| rdh_agent_environment | read_only | True | False | True | False |
| rdh_agent_health | read_only | True | False | True | False |
| rdh_agent_instructions | read_only | True | False | True | False |
| rdh_agent_manifest | read_only | True | False | True | False |
| rdh_agent_skills_get | read_only | True | False | True | False |
| rdh_agent_skills_list | read_only | True | False | True | False |
| rdh_plan_validate | computes | True | False | False | True |
| rdh_policy_evaluate | computes | True | False | True | False |
| rdh_policy_inspect | read_only | True | False | True | False |
| rdh_policy_list | read_only | True | False | True | False |
| rdh_profile_create | mutates_state | False | False | False | False |
| rdh_profile_inspect | read_only | True | False | True | False |
| rdh_profile_search | read_only | True | False | True | False |
| rdh_profile_update | mutates_state | False | False | False | False |
| rdh_profile_validate | read_only | True | False | True | False |
| rdh_profile_version | read_only | True | False | True | False |
| rdh_research_inspect | computes | True | False | True | False |
| rdh_research_resolve | computes | True | False | True | False |
| rdh_research_update | computes | True | False | True | False |
| rdh_research_validate | computes | True | False | True | False |
| recall_workspace_memory | read_only | True | False | True | False |
| remember_workspace_memory | mutates_state | False | False | True | False |
| search_datasets | read_only | True | False | True | False |
| submit_acquisition | requires_approval | False | True | True | True |
| validate_environment | read_only | True | False | True | True |
| validate_request | computes | True | False | True | False |
| verify_dataset | read_only | True | False | True | False |

判据说明：

* `readOnlyHint` 指不修改本地状态；`estimate_acquisition` 与 `rdh_plan_validate`
  不写库，但在 CDS 上会提交远端检索作业，因此 `openWorld=True`、`idempotent=False`。
* `destructiveHint` 只给会破坏既有工作的工具：`cancel_task` 与 `submit_acquisition`
  （后者会 supersede 同签名计划的未执行任务）。
* `rdh_research_update` 名为 update，实际无状态（按 overrides 重新解析），`readOnly=True`。

## 4. 凭据生命周期与泄露面

三类数据源凭据（`CDSAPI_KEY`、`EARTHDATA_TOKEN`、`CDSE_TOKEN`）以及
`CDSE_CLIENT_ID`/`CDSE_CLIENT_SECRET`、Earthdata `~/.netrc`、GEE Service Account：

* 存储：只在用户环境/钥匙串/文件中；仓库配置只保存 `env:` 引用。
* 传递：仅请求头（`Authorization` / `PRIVATE-TOKEN`）与 TLS；令牌不进入 URL；
  跨源重定向剥离 `Authorization`，https→http 降级拒绝。
* 隔离：每个适配器只解析自己的引用；无进程级“当前凭据”单例。
* 日志/异常：`core/redaction.py` 的值替换 + URL 签名参数脱敏；MCP 错误信封按敏感键名屏蔽。
* SQLite：`files.origin_uri` 写入前脱敏；`assets.origin_uri` 为崩溃恢复保留原始签名 URL，
  库文件/WAL/SHM 权限 `0600`，不进入任何对外视图。
* 对外视图：`api/task_view.py`、`scheduler/models.py::TaskStatusView`、MCP 计划/校验/
  状态输出、Studio API、前端均只看到脱敏 URL；计划扩展
  `planner.duplicates` 与 `planner.template_origin_uri` 已改为脱敏值。

负向证据（`tests/unit/test_security/test_credential_boundaries.py`）：

* 日志 formatter/filter 的 message 与 traceback 不含哨兵值；
* MCP 错误信封 message/detail 不含哨兵值；
* REST 响应字节不含哨兵值；
* 创建计划后 SQLite 文件原始字节不含任一哨兵值；
* 跨源隔离与 `env:` 解析边界由 `test_source_isolation_entrypoints.py` 覆盖。

## 5. 下载安全

| 边界 | 实现 | 测试 |
| --- | --- | --- |
| SSRF/私网/元数据地址 | `core/net.py::validate_network_target`，解析全部 A/AAAA 地址 | `test_network/test_egress_policy.py` |
| 重定向 | 手动逐跳、https 降级拒绝、跨源剥离 Authorization | `test_transfer/test_http_redirect.py` |
| 续传一致性 | HTTP `If-Range`（强 ETag/Last-Modified）、206 校验器比对；S3 `IfMatch`/`IfUnmodifiedSince` | `test_transfer/test_resume.py`、`test_s3.py` |
| 响应大小 | 声明大小优先，未知大小硬上限；Provider JSON 8 MiB + 总时限 | `test_transfer/test_response_limit.py`、`test_remote_protocol.py` |
| 取消 | 进程级取消注册表，打断重试等待；远程任务取消 | `test_transfer/test_cancel.py`、`test_scheduler/test_cancellation.py` |
| 路径与输出沙箱 | staging/原子提交、MCP 输出限定 storage_root | `test_mcp/test_output_path_safety.py`、`test_quick_download_url_safety.py` |
| 完整性 | 请求契约 + 资产变量声明；动态大小不误判；失败绝不标记成功 | `test_integrity/*`、`test_scheduler/test_integrity_expectations.py` |
| 并发 | 路由名额原子占用；worker 身份含主机/pid | `test_network/test_routes.py`、`test_scheduler/test_identity.py` |

端到端：`tests/integration/test_network_remote.py` 启动真实子进程 agent + 本地 HTTP 文件服务器，
完成注册、下发、回传、SHA-256 复核；测试显式传 `--allow-private-egress`（生产默认拒绝私网）。

## 6. Agent / MCP 边界

* Agent 只规划与派发；下载由 `rdh-api` 后台作业执行；前端展示通过 REST/WS。
* `submit_acquisition` 默认后台派发并立即返回 `job_id` 与任务组；只有显式传 `max_workers`
  才同步执行（可用 `max_tasks` 限制规模）。长任务反馈通过 `get_task_status` 查询。
* 重复提交幂等返回既有任务组，不重复入队、不再派发。
* 计划/任务记录不含凭据；MCP 工具不能写任意目录（`get_manifest` 限于 storage_root）。

## 7. 测试与 CI

本地执行结果（每项均有 `docs/reports/evidence/` 日志与退出码）：

| 命令 | 结果 |
| --- | --- |
| `python -m pytest -m "not network" -q` | 2328 passed, 30 deselected, 0 failed |
| `python -m pytest -m "not network" --cov=researchdatahub` | 77.28%，门槛 75% reached |
| `ruff check src tests` | All checks passed |
| `ruff format --check src tests` | 431 files already formatted |
| `mypy src` | no issues in 248 source files |
| `python scripts/validate_mcp_tools.py` | PASS（42 tools，4 annotations） |
| `python scripts/export_mcp_tools.py --check` | up to date |
| 安全负向测试子集 | 66 passed |
| `npm run lint/typecheck/test/build` | 全部通过（3 tests） |
| `pip-audit --skip-editable` | No known vulnerabilities |
| `npm audit --audit-level=high` | 0 high/critical（3 low / 3 moderate，见残余风险） |
| `detect-secrets-hook --baseline .secrets.baseline` | 无基线外命中 |

CI（`.github/workflows/ci.yml`）包含五个 job：quality（3 OS × 2 Python）、coverage（门槛强制）、
mcp-contract、frontend（含依赖审计与 dist 漂移检查）、security（依赖审计/密钥扫描/负向测试）。
YAML 已本地解析校验；**GitHub Actions 实跑为 NOT_RUN**（未推送）。

本次修正的 CI 假绿点：

* 去掉 `-o addopts=""`，恢复 `--strict-markers` / `--strict-config`；
* 覆盖率从“只报告”改为 `fail_under=75` 强制失败；
* 前端 dist 与源码不同步（已重建并加入 CI 漂移检查）；
* 新增前端依赖审计步骤；
* `mcp-tools.json` 与注解变更同步重新生成。

## 8. 文档

更新：`docs/mcp.md`（42 工具、注解语义）、`docs/configuration/credentials.md`
（变量清单、生命周期、日志/DB/前端矩阵、轮换）、`docs/security/CREDENTIAL_SECURITY.md`
（B 类凭据通道与残余风险）、`docs/skills.md`、`docs/architecture/overview.md`、
`docs/agent-enablement.md`、`docs/reports/agent-enablement-audit.md`、`CONTRIBUTING.md`。

## 9. 残余风险

1. `assets.origin_uri` 在本地 SQLite 保留原始签名 URL（崩溃恢复/续传必需）；权限 0600，
   不进入任何对外响应。若放弃崩溃后自动恢复，可在终态清空该列。
2. npm 仍有 3 low / 3 moderate：mermaid 间接依赖与 vue-tsc/minimatch（dev-time）；
   high/critical 为 0。升级 mermaid 12 / vue-tsc 3 属跨大版本，未在本次强行升级。
3. SSRF 校验与真实连接之间存在理论 TOCTOU 窗口（`core/net.py` 已注明）；httpx 不支持
   固定已校验 IP。
4. GitHub Actions 与真实数据源在线下载未执行；前者需推送，后者需用户自己的凭据。

## 10. 判定

* 代码、离线测试、协议、凭据、下载安全：**PASS**（证据见上表与 evidence 目录）。
* 整体交付：**CONDITIONAL_PASS**（等待 CI 实跑与真实凭据环境复验）。
* 未运行项不折算为通过：GitHub Actions 与在线数据源明确标记 **NOT_RUN**。
