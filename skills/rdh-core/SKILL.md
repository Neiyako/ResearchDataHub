---
name: rdh-core
description: ResearchDataHub（RDH）的强制入口 Skill。新连接或不确定该用哪个 Skill 时先读本文件：它规定 Bootstrap、版本核对、Profile 复用、Policy 强制、审批与派发即停纪律。任何下载/采集/计划操作都必须先满足本 Skill 的硬性约束。
metadata:
  type: entry
  version: "1.0.0"
  stage: "0/4"
  requires: []
  tools:
    - rdh_agent_bootstrap
    - rdh_agent_instructions
    - rdh_agent_skills_list
    - rdh_agent_health
    - recall_workspace_memory
    - remember_workspace_memory
---

# rdh-core —— 先理解 RDH，再执行

## 1. 第一个调用：Bootstrap

```text
rdh_agent_bootstrap()
```

它一次返回：RDH 版本、API/MCP 版本、工具分组、Skills、Profile/Policy 摘要、数据源/存储/DBAS 状态、告警与下一步动作。**不要**为了理解 RDH 去通读仓库或猜测能力。

需要更完整的清单时再调用 `rdh_agent_manifest()`；需要规则全文时调用 `rdh_agent_instructions(level="compact" | "detailed")`。

## 2. 版本与环境核对（硬性）

在动手前检查 Bootstrap/`rdh_agent_environment` 的以下字段，与你的预期不一致就**停下来说明差异**：

- `runtime.package_version` 与 `runtime.package_path`：实际运行的是 worktree 源码、源码目录，还是 site-packages 安装版；
- `environment.schema_version`：数据库 schema 版本；
- `environment.storage_writable` 与 `database_ready`。

真实事故：Agent 按 worktree 源码推断行为，实际 CLI 执行的是安装版 1.2.1，导致拆分粒度与 probe 判断全错。**以实际运行为准，不以你看到的源码为准。**

## 3. 标准工作流

```text
Bootstrap → 加载相关 Skill → Profile 匹配 → 需求解析 → 数据集匹配
→ 能力检查 → 采集建议 → 计划创建 → Policy 校验 → 用户审批 → 派发 → 交接
```

- 普通操作只加载 `rdh-core`；
- 科研需求加 `rdh-research-intake`；
- 数据集识别用 `data-discovery`；
- 下载执行用 `data-acquisition`；
- 校验用 `data-validation`；
- 派发/交接用 `rdh-task-handoff`；
- 注册 DBAS 用 `rdh-dbas-integration`。

## 4. 硬性纪律（不可绕过）

1. **科学参数优先复用 Profile**：变量、区域经纬度、垂直层、时间分辨率。不要重复问已知值。
2. **不确定就问**：只问会改变科学正确性的缺失项；不要把猜测写成事实。
3. **选源复用证据**：Route Registry、历史执行记录。禁止为选路另跑 curl/cdsapi 测速（ADR-0013）。
4. **不做尺寸探测**：NCAR 的 HEAD 与 GET 成本相当；`probe_size` 默认关闭。
5. **Policy 由 RDH 强制**：计划在落库/确认/提交前会校验；违规返回结构化 `violations`，修正后重试，不换端点绕过。
6. **审批是真实状态**：必须由 `create_execution_plan` 的一次性令牌或 Studio 的确认状态表示；Agent 不能自称“用户已同意”。
7. **派发即停**：提交成功后立即结束，不轮询、不 sleep、不自建进度页；返回任务 ID 与查看入口。
8. **失败归因要有证据**：分清超时、503、限流、配置冲突；没有证据就报 BLOCKED。
9. **不改配置绕过状态**：失败任务用 retry/新计划，不用改 `segment_hours` 掩盖问题。
10. **不输出凭据**；不把密钥写进聊天、Skill 或日志。
11. **工作区记忆（强制）**：开始任务前用 `recall_workspace_memory` 检索同类任务的失败与
    最优路径；任务结束后必须用 `remember_workspace_memory` 记录——失败写错误现象、原因与
    规避方式，成功写达成结果的最短路径与验证证据。记忆是历史主张，套用前用当前工具结果
    复核；不写凭据。

## 5. 结论口径

只用 `PASS` / `BLOCKED` / `NOT_VERIFIED` / `NOT_RUN`。`NOT_RUN` 不等于 `PASS`；`UNKNOWN` 不等于 `SUPPORTED`。

## 6. 工具分组（速查）

- Agent：`rdh_agent_*`
- Profile：`rdh_profile_*`
- 研究需求：`rdh_research_*`
- Policy：`rdh_policy_*`、`rdh_plan_validate`
- 数据集：`search_datasets` / `inspect_dataset` / `compare_datasets`
- 采集：`validate_request` / `estimate_acquisition` / `create_execution_plan` / `submit_acquisition`
- 任务：`get_task_status` / `cancel_task`
- 校验/清单：`verify_dataset` / `get_manifest`
- 工作区记忆：`recall_workspace_memory` / `remember_workspace_memory`
