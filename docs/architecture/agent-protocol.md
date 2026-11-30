# Agent 协议（MCP）

RDH 通过 **MCP over stdio** 与 Agent 通信。传输、工具 schema 与错误信封都是稳定契约。

## 连接

```text
transport: stdio
command:   rdh-mcp
args:      []  或 ["--root", "<状态根>"]
env:       RDH_ROOT=<状态根>
```

stdout 只允许协议帧；日志走 stderr。缺少 MCP SDK 时服务器启动失败并返回退出码 2，
不会进入"假运行"状态。

## 返回信封

成功：

```json
{
  "ok": true,
  "data": { "...": "工具特有内容" },
  "error": null,
  "meta": { "tool": "search_datasets", "schema_version": "1.0", "duration_ms": 3.4 }
}
```

失败：

```json
{
  "ok": false,
  "data": {},
  "error": {
    "code": "not_found",
    "message": "...",
    "hint": "...",
    "retryable": false,
    "detail": { "...": "..." }
  },
  "meta": { "tool": "...", "schema_version": "1.0", "duration_ms": 1.0 }
}
```

业务失败也是正常响应（`ok=false`），Agent 可按 `error.code` 分支。
未知异常统一为 `internal_error`，不包含堆栈或密钥。

## 18 个工具

| 副作用 | 工具 |
|---|---|
| `read_only`（12） | `search_datasets` `inspect_dataset` `compare_datasets` `get_provider_capabilities` `get_environment_requirements` `check_environment` `validate_environment` `get_execution_plan` `get_task_status` `list_workers` `verify_dataset` `get_manifest` |
| `computes`（2） | `validate_request` `estimate_acquisition` |
| `mutates_state`（3） | `create_execution_plan` `cancel_task` `get_manifest` |
| `requires_approval`（1） | `submit_acquisition` |

完整入参说明见 [MCP 接口](../mcp.md)。

## 两阶段执行

1. `create_execution_plan` 落库计划并返回一次性 `approval_token`；
2. 用户确认后，`submit_acquisition` 校验 HMAC 签名、计划指纹、有效期与未使用状态；
3. 校验失败时**不做任何副作用**；同一计划重复提交返回既有任务组。

## 没有 bootstrap 工具

本版本**没有** `agent_bootstrap` / `rdh.agent.bootstrap` 工具。Agent 的引导由
[Skills](../../skills/) 与上述工具完成：先 `search_datasets` / `check_environment`，
再进入规划流程。

## 相关

- [MCP 接口](../mcp.md)
- [Agent 概览](../agents/overview.md)
