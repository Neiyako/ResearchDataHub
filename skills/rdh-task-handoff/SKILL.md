---
name: rdh-task-handoff
description: 在 RDH 中把已批准的计划可靠派发出去，然后立即结束 Agent 本轮：返回 plan_id、任务组、进度查看入口与剩余告警，不轮询、不 sleep、不自建进度页。适用于 submit_acquisition 成功之后，或用户问“任务交出去了吗/在哪看进度/失败了怎么办”。
metadata:
  type: workflow
  version: "1.0.0"
  stage: "4/4"
  requires:
    - rdh-core
    - data-acquisition
  tools:
    - submit_acquisition
    - get_execution_plan
    - get_task_status
    - cancel_task
    - recall_workspace_memory
    - remember_workspace_memory
---

# rdh-task-handoff —— 派发即停

## 1. 派发前

- 先调用 `recall_workspace_memory`，检索同一数据源/变量/错误码的历史失败与最优路径；
- 计划已通过 Policy 校验（`create_execution_plan` 已返回 token 或 `rdh_plan_validate` 显示 `ok`）；
- 用户已明确确认；令牌来自 RDH，不是 Agent 自称；
- 记录 `plan_id`、`task_count`、涉及的 source 与预计字节数。

## 2. 派发

```text
submit_acquisition(plan_id=..., approval_token=..., open_ui=true, max_workers=?, max_tasks=?)
```

- 未提供 `max_workers` 时，RDH 会把任务交给**独立 `rdh-api` 进程**后台执行；
  只有健康检查通过且作业被接受才返回 `execution_started=true` 与 `handoff.execution`
  （`job_id` / `worker_id` / `pid` / `health`）。
- `open_ui=true` 时还会打开 `http://127.0.0.1:8765/downloads`；无桌面环境可传
  `open_ui=false`，后台执行仍然继续。
- 若 `execution_started=false`，把 `handoff.warning` 如实告诉用户，并给出
  `rdh task run <plan_id>` / `rdh app open`；不要把启动失败说成"下载失败"。
- 成功：返回 `queued_tasks`、`task_count`、`approval.consumed=true`；
- 重复提交：返回 `duplicate=true` 与既有任务组，**不要**再消耗令牌或再次入队；
- 违规：返回 `policy_violation` 与 `violations`，修正后重新生成计划，不换端点绕过。

## 3. 交接摘要（本轮最后一段输出）

必须包含：

1. `plan_id`；
2. 已入队任务数 / 总任务数；
3. 查看进度的位置：
   - Studio（已自动打开）：`http://127.0.0.1:8765/downloads`；
   - 手动打开：`rdh app open`；
   - CLI：`rdh task status <task_id>`；
   - API：`GET /api/downloads/snapshot`；实时：`WS /ws/downloads`；
4. 剩余告警（如未满足变量、未验证路线、Profile 为 draft）；
5. 明确一句：**下载在 RDH 中独立继续，Agent 本轮结束**；
6. 派发后调用 `remember_workspace_memory` 记录本次派发的路径与结果（含失败原因与规避方式）。

## 4. 禁止事项

- 不轮询 `get_task_status`；不 `sleep` / `until` 等待；不自建进度页或后台监控脚本。
- 不等待下载完成才回复；不以“我继续盯着”作为交付。
- 不在派发后修改配置来“优化”正在跑的任务。
- 不把长日志或工具 JSON 原样贴给用户。

## 5. 失败与恢复

- 先读错误码与证据（HTTP 状态、`error.code`、`last_error`），再归因；
- 没有证据就报 `BLOCKED`，不要编原因；
- 失败任务用 `retry` / 新建计划；不要改 `segment_hours` 等配置绕过“FAILED 不可回退”；
- 取消用 `cancel_task`，逐条报告 `skipped` 与原因；
- Agent 退出、MCP 断开、浏览器关闭都不影响已入队任务。
