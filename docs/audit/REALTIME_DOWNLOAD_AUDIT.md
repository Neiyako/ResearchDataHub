# 实时下载审计：从「每秒重读整库」到事件驱动

> 审计时间：2026-11-29　分支：`feat/rdh2-local-workbench`
> 结论标签：`PASS` / `CONDITIONAL_PASS` / `FAIL` / `INSUFFICIENT_EVIDENCE` / `NOT_RUN`
> 本文件只记录可从代码、命令或浏览器复现的观察。

---

## 1. 改造前事实（代码审计）

| 事实 | 位置 | 影响 |
|---|---|---|
| WebSocket 每 1 秒重建一次全量快照 | `api/ws.py`（改造前） | 服务端高频读库，任务越多读放大越严重 |
| 传输层已有 `on_progress` 回调，但只在 chunk 写入时调用 | `transfer/base.py` | 有真实进度源，但没有接到任务/用户级事件 |
| worker 只在任务结束时写事件 | `scheduler/worker.py` | 下载过程中前端看不到速度、ETA、字节增量 |
| 没有事件序号、没有断线回放、没有客户端去重 | 全局 | 重连后只能靠下一次全量快照，无法判断丢了哪些状态事件 |
| 数据库没有事件日志表 | `manifest/schema.py`（v4） | 进程重启后历史生命周期事件不可回放 |

**结论**：改造前是「服务端轮询伪装成实时」；传输层能力存在，但缺事件总线、采样、序号与回放。

---

## 2. 改造后结构

```
传输层 on_progress（每 chunk）
        │
        ▼
ProgressRecorder（250 ms 采样、EWMA 速度、ETA、live 状态）
        │  publish(ProgressEvent)
        ▼
EventBroker（进程内 ring buffer + 有界订阅队列 + sequence/event_id）
        │                         │
        │                         └── ProgressJournal（仅生命周期事件，批量写 SQLite v5）
        ▼
WebSocket /ws/downloads
  连接：可选 since → 先回放事件，再发权威快照（含 live 叠加）
  在线：只推事件；5 s heartbeat；15 s 快照对账
        │
        ▼
Vue 响应式状态（event_id 去重、sequence 排序、断线重连带 since）
```

### 2.1 统一事件信封

`event_id / event_type / task_id / plan_id / job_id / source_id / request_id / timestamp / sequence / payload`
（`src/researchdatahub/progress/events.py`）

任务事件：`task.created`（保留）、`task.queued`、`task.started`、`task.progress`、
`task.speed.updated`、`task.file.completed`、`task.file.failed`、`task.retry.started`、
`task.paused`、`task.resumed`、`task.cancelled`、`task.download.completed`、
`task.validation.started`、`task.validation.completed`、`task.completed`、`task.failed`。

数据源事件：`source.health.updated`、`source.worker.updated`、`source.queue.updated`、
`source.speed.updated`、`source.rate_limited`。

跨系统事件：`dbas.import.requested`、`dbas.import.completed`、`dbas.import.failed`。

### 2.2 采样与性能

| 机制 | 取值 | 说明 |
|---|---|---|
| 进度采样 | 250 ms / task | 传输层可以每 chunk 回调，事件总线不逐 chunk 发 |
| 速度事件 | 1 s / task | EWMA（alpha=0.35），另给从任务开始的平均速度 |
| 生命周期 | 立即发布 | 状态事件不会被采样窗口吞掉 |
| 事件日志 | 仅生命周期 | 进度事件不落库；跨重启实时值由快照 `live` 给出 |
| 慢客户端 | 有界队列 1000 | 队列满时移除最旧的**进度**事件，保留生命周期 |
| 对账快照 | 15 s | 只做最终一致性，不承担进度更新 |

### 2.3 续传速度口径

首个 `ProgressUpdate` 可能从 `start_offset` 开始。记录器把首个字节数作为本次 attempt
的基线（`start_bytes`），速度只按本次新增字节计算；`fraction` 与 ETA 仍按已完成总字节计算。
回归测试：`tests/unit/test_progress/test_recorder.py::test_resumed_download_does_not_inflate_speed`。

### 2.4 重连与回放

客户端保存 `lastSeq` 与已见 `event_id`：
1. 断线后指数退避重连（1→10 s），带 `?since=<lastSeq>`；
2. 服务端先回放 `sequence > since` 的事件（内存优先，缺口由 SQLite 日志补齐），
   再发权威快照；快照 `seq` 作为新基线；
3. 客户端丢弃 `sequence <= lastSeq` 与重复 `event_id`；
4. 快照始终覆盖本地状态，回放只补齐生命周期历史。

---

## 3. 实际验证

### 3.1 自动化（PASS）

| 用例 | 覆盖 | 结果 |
|---|---|---|
| `tests/unit/test_progress/test_events.py`（7） | 序号、事件 ID、回放、缺口、队列替换、live、日志持久化 | PASS |
| `tests/unit/test_progress/test_recorder.py`（4） | 250 ms 节流、速度/ETA、续传基线、终态清理 | PASS |
| `tests/unit/test_scheduler/test_realtime_pipeline.py`（2） | 真实本地 HTTP 慢速下载 → worker → 事件顺序/单调字节/速度/ETA | PASS |
| `tests/unit/test_api/test_websocket.py`（3） | 快照、plan 过滤、`since` 回放顺序 | PASS |
| `tests/unit/test_manifest/test_migration_v5.py`（2） | v4→v5 升级、事件表与交接表 | PASS |

### 3.2 浏览器（PASS，模拟慢速源）

用 `/tmp/rdh_live_server.py` 启动真实 RDH 执行链 + 本地慢速 HTTP 源（合成 NetCDF，
明确不是真实 ERA5 数据），在浏览器中触发计划并采样下载卡片：

| 时间 | 进度 | 已下载 | 速度 | ETA | Worker/源 |
|---|---|---|---|---|---|
| 0.0 s | 20% | 3.0 MiB / 15.3 MiB | 1.4 MiB/s | 9 s | 1 / ncar 1.4 MiB/s |
| 0.6 s | 26% | 4.0 MiB | 1.4 MiB/s | 8 s | 1 |
| 1.2 s | 33% | 5.0 MiB | 1.4 MiB/s | 7 s | 1 |
| 1.8 s | 39% | 6.0 MiB | 1.4 MiB/s | 6 s | 1 |
| 2.7 s | 46% | 7.0 MiB | 1.4 MiB/s | 6 s | 1 |
| 3.3 s | 52% | 8.0 MiB | 1.4 MiB/s | 5 s | 1 |
| 3.9 s | 59% | 9.0 MiB | 1.4 MiB/s | 4 s | 1 |

完成后卡片显示 `文件 1 / 1`、`完整性验证通过（1）`。

### 3.3 未验证（不能报 PASS）

| 项 | 状态 | 原因 |
|---|---|---|
| 真实 CDS/NCAR 大文件下载 | **NOT_RUN** | 无凭据/许可；不使用大规模外网下载做架构测试 |
| 浏览器内 WebSocket 断线重连 | **NOT_RUN**（界面） | 后端回放用例 PASS；浏览器断网未自动化 |
| 多个浏览器同时连接的性能 | **NOT_RUN** | 需要压测环境 |
| Windows/Linux 实机 | **NOT_RUN** | 仅在 macOS 验证 |

---

## 4. 关键文件

| 文件 | 作用 |
|---|---|
| `src/researchdatahub/progress/events.py` | 事件模型、Broker、订阅队列、序号与 live |
| `src/researchdatahub/progress/recorder.py` | 采样、速度、ETA、续传基线、源聚合 |
| `src/researchdatahub/progress/journal.py` | 生命周期事件 SQLite 批量日志 |
| `src/researchdatahub/scheduler/worker.py` | 生命周期事件发布（下载/校验/完成/失败/隔离） |
| `src/researchdatahub/scheduler/source_isolation.py` | 按源事件与速度聚合 |
| `src/researchdatahub/api/runner.py` | 作业级 recorder、传输 `on_progress` 注入 |
| `src/researchdatahub/api/ws.py` | 快照 + 回放 + 事件推送 + 心跳/对账 |
| `frontend/src/views/DownloadsView.vue` | 事件消费、去重、断线重连、实时卡片 |
| `frontend/src/views/TaskDetailView.vue` | 详情实时统计与 DBAS 交接 |
