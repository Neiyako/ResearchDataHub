# RDH 本地 API：实时进度、磁盘与 DBAS 交接

> 基址：`http://127.0.0.1:8765`（`rdh-api`）
> 鉴权：同源网页放行；外部程序带 `X-RDH-Key: <local_api_key>`。
> 完整 OpenAPI：`GET /openapi.json` / `GET /docs`

---

## 1. 实时进度 WebSocket

`GET /ws/downloads?plan_id=<可选>&since=<可选序号>`

客户端须用 `X-RDH-Key`（或 `Authorization: Bearer`）鉴权；WebSocket 也只在握手头提供密钥，不接受查询串 `?token=`（避免密钥进入访问日志）。

### 1.1 帧

```json
{"type":"snapshot","seq":42,"resync":false,
 "snapshot":{...},"tasks":[...],"views":[...],
 "live":{"task-id":{"bytes_written":123,"expected_bytes":456,"speed_bps":789,"eta_seconds":1.2}}}
```

```json
{"type":"events","seq":43,"events":[
 {"event_id":"evt-...","event_type":"task.progress","task_id":"...","plan_id":"...",
  "job_id":"...","source_id":"ncar","request_id":"...",
  "timestamp":"2026-11-29T04:00:00+00:00","sequence":43,
  "payload":{"bytes_written":123,"expected_bytes":456,"fraction":0.27,
             "speed_bps":789,"avg_speed_bps":700,"eta_seconds":1.2}}
]}
```

```json
{"type":"heartbeat","seq":43}
{"type":"error","message":"..."}
```

### 1.2 语义

- 连接时若 `since>0`：先回放 `sequence > since` 的事件，再发快照；快照是权威基线。
- `snapshot.resync=true` 表示 `since` 早于内存最旧事件；客户端应丢弃本地增量并以快照为准。
- 15 s 对账快照只修正漂移，进度更新靠事件。
- 客户端应按 `event_id` 去重、按 `sequence` 排序，忽略 `sequence <= lastSeq`。

---

## 2. 磁盘选择

| 方法 | 路径 | 请求 | 响应 |
|---|---|---|---|
| GET | `/api/storage/disks` | `include_network` | `{platform, disks:[DiskInfo]}` |
| POST | `/api/storage/disks/browse` | `{disk_id, path?}` | 目录条目 + `disk_id/mount_point` |
| POST | `/api/storage/disks/probe` | `{disk_id, required_bytes?}` | `status/free_bytes/total_bytes/mount_point` |
| POST | `/api/storage/disks/create-dir` | `{disk_id, parent, name}` | `{ok, created, status, path...}` |

`DiskInfo`：`disk_id/name/label/mount_point/total_bytes/used_bytes/free_bytes/used_ratio/
filesystem/kind/writable/status/is_system/external/removable/suggested_path`。

越界路径（`..`、符号链接逃逸）返回 `INVALID_PATH`，不会读取磁盘外内容。

---

## 3. DBAS 交接

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/integrations/dbas/status?probe=true` | 配置/可连接性/队列/最近记录 |
| PUT | `/api/integrations/dbas/settings` | 保存 `enabled/python/project_root/dataset_id/volume_id/mode/target_dir/auto_import/timeout_seconds` |
| POST | `/api/integrations/dbas/export/{view_id}` | 只生成并落盘清单，不联系 DBAS |
| POST | `/api/integrations/dbas/send/{view_id}` | 生成清单并提交 DBAS；失败留在队列 |
| GET | `/api/integrations/dbas/imports?view_id=&limit=` | 交接记录 |
| POST | `/api/integrations/dbas/imports/{import_id}/retry` | 重试；`REGISTERED` 直接返回 |
| POST | `/api/integrations/dbas/sync` | 批量重试待处理（`{limit}`） |

`export/send` 请求体（均可选）：

```json
{"mode":"reference|copy","dataset_id":"era5_cloud_water",
 "volume_id":"rdh-downloads","target_dir":null,"allow_incomplete":false}
```

响应：

```json
{"import":{...dbas_imports 行...},
 "manifest":{"manifest_id":"rdh-manifest-...","path":"...","integrity":{...},"files":1},
 "result":{"ok":true,"status":"imported","result":{...DBAS JSON...}}}
```

错误：
- 视图不存在 / 未验证文件 / 路径逃逸 → 4xx + 结构化 `error.detail`
- DBAS 不可用 → **200**，`import.state=IMPORT_REQUESTED`，`error` 说明可重试
  （下载结果不回滚）

---

## 4. 事件类型（稳定清单）

任务：`task.queued`、`task.started`、`task.progress`、`task.speed.updated`、
`task.file.completed`、`task.file.failed`、`task.retry.started`、`task.paused`、
`task.resumed`、`task.cancelled`、`task.download.completed`、
`task.validation.started`、`task.validation.completed`、`task.completed`、`task.failed`。

数据源：`source.health.updated`、`source.worker.updated`、`source.queue.updated`、
`source.speed.updated`、`source.rate_limited`。

跨系统：`dbas.import.requested`、`dbas.import.completed`、`dbas.import.failed`。
