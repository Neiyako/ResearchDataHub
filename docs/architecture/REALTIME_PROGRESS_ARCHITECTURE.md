# 实时进度架构

> 实现位置：`src/researchdatahub/progress/`、`api/ws.py`、`scheduler/`、`frontend/src/views/`
> 借鉴结论与源码证据见 `docs/architecture/OPEN_SOURCE_DOWNLOAD_ENGINE_RESEARCH.md`。

---

## 1. 分层

| 层 | 职责 | 代码 |
|---|---|---|
| 事实 | 每 chunk 的 `ProgressUpdate`、状态机转换 | `transfer/base.py`、`core/state.py` |
| 投影 | 采样、EWMA 速度、ETA、live 状态、源聚合 | `progress/recorder.py` |
| 分发 | 序号、event_id、ring buffer、有界订阅、日志 | `progress/events.py`、`progress/journal.py` |
| 传输 | 快照 + 回放 + 事件帧 | `api/ws.py` |
| 呈现 | 去重、排序、断线重连、实时卡片 | `DownloadsView.vue`、`TaskDetailView.vue` |

**事实源仍是 SQLite manifest**；事件总线是进程内投影，崩溃后由 manifest + 快照恢复。

---

## 2. 事件契约

```json
{
  "event_id": "evt-<uuid>",
  "event_type": "task.progress",
  "task_id": "task-...",
  "plan_id": "plan-...",
  "job_id": "job-...",
  "source_id": "ncar",
  "request_id": "plan-...-v1",
  "timestamp": "2026-11-29T04:00:00+00:00",
  "sequence": 42,
  "payload": {}
}
```

`sequence` 进程内单调递增，启动时由 `progress_events.MAX(sequence)` 续接；
`event_id` 用于客户端去重。未知 `event_type` 客户端应忽略（向前兼容）。

### 2.1 任务 payload 约定

| 事件 | 关键字段 |
|---|---|
| `task.started` | `file_name, expected_bytes, attempt, max_attempts, source_id` |
| `task.progress` | `bytes_written, expected_bytes, fraction, speed_bps, avg_speed_bps, eta_seconds, elapsed_seconds, resumed` |
| `task.file.completed` | `bytes_transferred, duration_seconds, transport_id` |
| `task.validation.completed` | `status, permits_completion, failures, report_id` |
| `task.completed` | `file_path, size_bytes, report_id,resumed` |
| `task.failed` | `error_code, error, retry, retry_at, state` |

### 2.2 不可混淆的层级

- **chunk/request 进度**：传输层内部，不直接进事件总线；
- **task/file 进度**：`task.progress`，每 250 ms 一条；
- **view 聚合**：前端按 `request_id/plan_id` 把多个 task 合并成用户任务；
- **验证进度**：独立 `task.validation.*`，不混入下载百分比；
- 总大小未知时 `fraction=null`，ETA 不猜。

---

## 3. 采样与速度

```
instant = (bytes_now - bytes_last) / (t_now - t_last)
speed   = 0.35 * instant + 0.65 * speed_prev
avg     = (bytes_now - start_bytes) / (t_now - task_start)
eta     = (expected - bytes_now) / speed      # 仅 expected>0 且 speed>0
```

`start_bytes` 在首个回调时初始化，避免续传前缀污染速度。
`task.progress` 250 ms 节流，`task.speed.updated` 1 s 节流，完成时强制一条。

---

## 4. WebSocket 协议

| 帧 | 字段 | 说明 |
|---|---|---|
| `snapshot` | `seq, snapshot, tasks, views, live, resync` | DB 事实 + 运行中任务实时叠加 |
| `events` | `seq, events[]` | 一批事件（最多 200 条） |
| `heartbeat` | `seq` | 5 s 无事件时发送 |
| `error` | `message` | 快照构建失败 |

连接流程：
1. 可选 `?since=<sequence>`；
2. 若 `since>0`：先回放 `sequence > since` 的事件（内存 + SQLite 生命周期日志）；
3. 再发快照（权威基线）；
4. 在线只推事件；15 s 补一次快照做最终一致性。

**为什么先回放后快照**：若先发快照，客户端会把 `snapshot.seq` 当成已见水位，
随后回放的事件会被当旧事件丢弃。先回放、后快照，语义是「补齐历史，再用事实覆盖」。

**慢客户端**：每个连接一个有界队列（1000）。满时移除最旧的非生命周期事件；
生命周期事件优先保留。慢客户端只会丢进度，不会拖慢传输线程。

---

## 5. 持久化与恢复

- 只把生命周期事件写入 `progress_events`（schema v5），批量 50 条 / 250 ms；
- 进度事件不落库，避免写放大；
- 进程重启：任务状态由 manifest 恢复；`EventBroker` 序号从日志续接；
- 作业恢复：`release_expired + run` 继续未完成任务；前端重连拿快照。

---

## 6. 失败模式

| 场景 | 行为 |
|---|---|
| WebSocket 断开 | 下载不受影响；客户端退避重连并带 `since` |
| 前端刷新 | 新连接拿快照；`lastSeq=0`，不回放历史 |
| 事件日志写失败 | 总线继续工作；日志线程记录 `failed=True`，不阻断下载 |
| 进度回调异常 | `TaskExecutor._notify` 吞掉并 debug 记录，不影响任务 |
| 慢客户端 | 有界队列丢最旧进度；生命周期保留 |
| 任务终态 | 先写数据库，再发布终态事件；终态粘性 |
| 服务重启 | 事件总线重新建立；旧作业由 manifest/恢复服务接管 |

---

## 7. 测试证据

- 真实本地 HTTP 慢速下载的事件顺序/单调字节/速度/ETA：
  `tests/unit/test_scheduler/test_realtime_pipeline.py`（PASS）
- 回放与去重：`tests/unit/test_api/test_websocket.py::test_reconnect_replays_events_after_sequence`（PASS）
- 采样/续传速度：`tests/unit/test_progress/test_recorder.py`（PASS）
- 浏览器实测：进度 20%→59%、速度 1.4 MiB/s、ETA 9→4 s（见实时审计 §3.2）
