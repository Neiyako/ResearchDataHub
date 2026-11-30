# 架构概览

RDH 是模块化单体：一个 Python 包，内部按职责分层，CLI 与 MCP 共用同一套 Core service。

```text
+--------------------------- 接口层 ---------------------------+
|  CLI (rdh)              MCP Server (rdh-mcp, stdio)          |
+-------------------------------+------------------------------+
                                |
+--------------------------- 业务层 ---------------------------+
| catalog | environment | routing | planner | scheduler        |
| transfer | integrity | manifest | reporting | storage        |
+-------------------------------+------------------------------+
                                |
+--------------------------- 核心层 ---------------------------+
| core.models（数据契约） | core.state（状态机） | core.errors |
+--------------------------------------------------------------+
```

## 目录映射

| 目录 | 职责 |
|---|---|
| `core/` | Pydantic 数据契约、状态机、错误类型 |
| `config/` | YAML 加载、schema 校验、`env:` 展开 |
| `catalog/` | 逻辑数据集目录 |
| `sources/` | 数据源适配器（CDS / NCAR / Earthdata 等） |
| `environment/` | 依赖/凭据/端点/磁盘检查 |
| `routing/` | route 能力矩阵、探测、qualification、选择 |
| `planner/` | 请求 → 计划 → 任务拆分 |
| `scheduler/` | 领取、租约/心跳、重试、恢复、对账 |
| `transfer/` | HTTP / S3 / CDS API 传输，续传与重试 |
| `storage/` | staging/raw/quarantine、原子提交、路径安全 |
| `integrity/` | 大小/校验和/格式/NetCDF/变量/时间/元数据检查 |
| `manifest/` | SQLite schema、迁移、仓储、状态查询 |
| `reporting/` | 报告与交付清单 |
| `interfaces/mcp/` | 18 个 MCP 工具、schema、审批 |
| `cli/` | Typer 命令 |
| `platform/` | 平台识别与用户级目录约定 |

## 设计约束

- 业务规则不写在 CLI/MCP handler 里；接口层只解析参数、调用 service、包装结果。
- 科学处理逻辑不出现平台分支；平台差异集中在 `platform/` 与适配器。
- 数据契约版本（`MODELS_VERSION`）与软件版本独立演进。
- 失败显式返回，不把"未验证"标记为"通过"。

## 相关

- [Agent 协议](agent-protocol.md)
- [任务运行时](task-runtime.md)
- [路由与策略](routing-and-policy.md)
- [模块边界](../module-boundaries.md)
