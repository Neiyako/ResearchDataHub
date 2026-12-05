# 路由与策略

RDH 的"策略"是**路由与下载策略**，不是独立的通用 Policy Engine。
它决定"这份数据可以从哪条路线取、当前是否值得取、取的时候受什么约束"。

## Route 模型

一条 route 由 dataset / source / transport / adapter 组合而成。
能力矩阵记录每条 route 的：

- 实现状态（verified / unverified / not_implemented）；
- 变量、时间、区域、格式、分辨率能力；
- 可选依赖是否可用；
- qualification（见下）。

## Qualification

| 状态 | 含义 |
|---|---|
| `DISCOVERED` | 已发现，未验证 |
| `QUALIFIED` | 通过探测/基准，可优先使用 |
| `DEGRADED` | 可用但近期失败或性能下降 |
| `FAILED` | 探测失败 |
| `EXPIRED` | 超过有效期，需重新探测 |

默认有效期 14 天（`routing.qualification_ttl_days`）。过期 route 不会被静默当作可用；
下一次评估必须重新 probe。

## 探测

- `rdh route evaluate --no-probe` 只用已有证据；
- 不带 `--no-probe` 时对候选 https 端点做低字节量 HEAD；
- 探测不等于下载，不消耗数据配额（CDS 的取数请求除外，见 ADR-0014）。

## 选择

- 小任务可用已 qualified 的 route；
- 中等任务比较候选；
- 大任务要求 benchmark 证据；
- 速度不能抵消来源不一致或能力不匹配。

每次选择都记录原因，写入 route 经验与计划元数据。

## 策略约束

- 单次响应默认不超过 400 MiB；
- 单计划任务数上限 500；
- 同一数据源并发上限；
- 磁盘低于阈值停止落盘；
- 不覆盖已有正式文件。

## 相关

- [Route Intelligence](../route-intelligence.md)
- [MCP 接口](../mcp.md)
- [决策记录](../decisions/)
