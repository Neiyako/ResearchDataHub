---
name: rdh-dbas-integration
description: 把 RDH 校验通过的数据集登记到 DBAS：生成 rdh.dataset-export/v1 清单、发送/导入、查看状态与失败队列并重试。适用于用户说“把这次下载登记到 DBAS/同步到数据库/查登记状态”时。凭据由 DBAS 管理，RDH 与 Agent 都不读取或回显令牌。
metadata:
  type: workflow
  version: "1.0.0"
  stage: "5/4"
  requires:
    - rdh-core
    - data-validation
  tools:
    - verify_dataset
    - get_manifest
---

# rdh-dbas-integration —— 校验后登记

## 1. 前置条件（硬性）

1. 数据已下载并完成完整性校验（`verify_dataset`），结论不是 `FAILED`；
2. 已生成交付清单（`get_manifest`），文件路径、大小、SHA-256 可核对；
3. DBAS 已配置：`GET /api/integrations/dbas/status` 返回可用；
4. 不把 DBAS 令牌、Cookie 或连接串写进聊天/Skill/日志。

## 2. 查询状态

```text
GET /api/integrations/dbas/status
GET /api/integrations/dbas/imports
```

状态语义：

- `not_configured`：尚未配置 DBAS，不要假装已登记；
- `configured` / `available`：可以发送；
- `pending` / `failed`：进入失败队列，可按 `retry` 重试；
- `synced`：已登记。

## 3. 发送与导入

```text
POST /api/integrations/dbas/export    # 生成 rdh.dataset-export/v1 清单
POST /api/integrations/dbas/send      # 发送到 DBAS
POST /api/integrations/dbas/retry     # 重试失败项
POST /api/integrations/dbas/sync      # 同步两端状态
```

- 清单里的路径是 RDH 权威副本或用户交付副本，必须与 `get_manifest` 一致；
- RDH 只记录两端状态，真正的注册由 DBAS 的导入 CLI 完成；
- 下载完成后的自动交接由执行器触发（`api/runner.py`），不是 Agent 轮询触发。

## 4. 失败处理

- 先看 `imports` 的 `error` 与状态，区分凭据/网络/清单格式；
- 清单格式问题：重新 `get_manifest`，不要手改 JSON；
- 凭据问题：让用户在 DBAS/DSH 侧配置，RDH 不索取令牌；
- 没有证据就报 `BLOCKED`，不要声称“已登记”。

## 5. 结论口径

- `PASS`：`imports` 显示成功且状态为已登记；
- `BLOCKED`：DBAS 未配置/不可达/凭据缺失；
- `NOT_VERIFIED`：只生成了清单但未确认 DBAS 侧导入；
- `NOT_RUN`：尚未调用发送接口。
