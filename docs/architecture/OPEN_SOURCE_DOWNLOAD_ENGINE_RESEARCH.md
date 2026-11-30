# 开源下载引擎实时进度架构调研

> 调研对象：aria2、Motrix、rclone。目的：为 ResearchDataHub（RDH）的实时进度架构提供**可验证的工程参考**，不复制第三方代码，不替换 RDH 下载引擎。
>
> 调研日期：2026-11-29。源码获取方式：`git clone --depth 1`，三个仓库均克隆成功。本文所有“源码结论”均来自本地克隆；官方文档结论单独标注。运行时行为未执行，见第 7 节。

## 1. 摘要

- **aria2**：引擎内部状态极简（只有 `WAITING` / `ACTIVE`，暂停只是一个请求标志），对外 `status` 是 RPC 读取时**派生**出来的；WebSocket 通知只带 `gid`，不带进度。可借鉴的是“事件只做失效通知、状态由查询接口派生、客户端按 key 裁剪响应”，而不是照搬它的轮询模型。
- **Motrix**：把 aria2 通知当作**触发信号**而非事实源，用 500 ms（活跃）/10 s（空闲）自适应轮询拿到权威任务列表，再以 16 ms trailing 窗口合并成**全量快照**推给 UI；SQLite 做元数据 sidecar，终态必须先 durable 再发布。这是三者中最接近 RDH“本地 API + WebSocket + SQLite”形态的参考。
- **rclone**：每个 RC 调用都是一个 `Job`，`_async` 把任务从 HTTP 请求生命周期中**切断**；`Job` 只负责生命周期，进度放在 `core/stats` 的 stats group 中。可借鉴的是“异步 job 契约 + 生命周期/进度分离 + 未知 ETA 返回 null”，但它本身**不做**作业持久化与重启恢复。

## 2. aria2

### 2.1 参考模块与关键文件

| 层 | 文件 | 关键类/函数 |
|---|---|---|
| RPC 注册与分发 | `src/RpcMethodFactory.cc` | `rpcMethodNames[]`、`rpcNotificationsNames[]`、`createMethod()` |
| RPC 方法实现 | `src/RpcMethodImpl.cc` / `.h` | `TellStatusRpcMethod::process`、`gatherProgressCommon`、`gatherStoppedDownload`、`GetGlobalStatRpcMethod::process` |
| RPC 请求模型 | `src/RpcRequest.h` | `RpcRequest{methodName, params, id, jsonRpc}` |
| HTTP/WebSocket 入口 | `src/HttpServer.cc`、`src/WebSocketSessionMan.cc/.h` | `/jsonrpc`、`/rpc`、`WebSocketSessionMan::onEvent`、`addNotification` |
| 引擎与任务 | `src/DownloadEngine.*`、`src/RequestGroup.*`、`src/RequestGroupMan.*` | `RequestGroup::State`、`RequestGroupMan::notifyDownloadEvent` |
| 终态记录 | `src/DownloadResult.h` | `error_code::Value result`、`completedLength`、`totalLength` |
| 统计 | `src/NetStat.*`、`src/SpeedCalc.*`、`src/TransferStat.h` | `NetStat::calculateDownloadSpeed`、`SpeedCalc::calculateSpeed` |
| 持久化 | `src/SaveSessionCommand.cc`、`src/SessionSerializer.h`、`src/DefaultBtProgressInfoFile.h` | `.aria2` 控制文件、session 序列化 |

### 2.2 状态模型

aria2 的引擎内部状态只有两个（`src/RequestGroup.h:80-86`）：

```cpp
enum State {
  STATE_WAITING,  // 在保留队列中
  STATE_ACTIVE    // 下载已开始
};
```

暂停不是独立状态，而是 `pauseRequested_` 标志（`src/RequestGroup.h:182`、`src/RequestGroup.cc:1020`）。任务从活动队列移回等待队列时，`RequestGroupMan` 把 `state` 设回 `STATE_WAITING` 并触发 `onDownloadPause`（`src/RequestGroupMan.cc:440-455`）。

对外状态则是在 RPC 读取时派生（`src/RpcMethodImpl.cc:1019-1029`）：

- `STATE_ACTIVE` → `active`
- 非 active 且 `isPauseRequested()` → `paused`
- 其他 → `waiting`

任务结束后，`RequestGroupMan` 生成 `DownloadResult` 并从活动组移除（`src/RequestGroupMan.cc:457-459`）。`tellStatus` 先查活动组，查不到再查 `DownloadResult`（`src/RpcMethodImpl.cc:1008-1017`）。终态映射在 `gatherStoppedDownload`（`src/RpcMethodImpl.cc:833-841`）：

- `error_code::REMOVED` → `removed`
- `error_code::FINISHED` → `complete`
- 其他 → `error`

**要点**：aria2 的“状态机”其实分成两层——运行期只有等待/活动 + 暂停标志，终态由结果对象的结果码决定。这样引擎热路径简单，但外部要拿到完整生命周期语义必须理解 `DownloadResult`。

### 2.3 事件通信机制

aria2 的事件是**引擎内部 Notifier → WebSocket 会话**的单向推送：

- `Notifier` 维护 `DownloadEventListener` 列表，`notifyDownloadEvent(event, group)` 同步分发给监听者（`src/Notifier.h:49-69`、`src/Notifier.cc`）。
- `WebSocketSessionMan` 实现 `DownloadEventListener`，把事件转成 JSON-RPC 通知，遍历所有 WebSocket session 写入文本帧（`src/WebSocketSessionMan.h:54-65`、`src/WebSocketSessionMan.cc:68-125`）。
- 通知方法名固定为 `aria2.onDownloadStart` / `onDownloadPause` / `onDownloadStop` / `onDownloadComplete` / `onDownloadError` / `onBtDownloadComplete`（`src/WebSocketSessionMan.cc:88-95`、`src/RpcMethodFactory.cc:99-108`）。
- 通知的 `params` 只有一个 `gid`（`src/WebSocketSessionMan.cc` 中 `eventSpec->put("gid", ...)`），**没有字节数、速度、总大小**。

事件触发点在 `RequestGroupMan`：

- 新任务进入活动队列 → `EVENT_ON_DOWNLOAD_START`（`src/RequestGroupMan.cc:582`）
- 暂停 → `EVENT_ON_DOWNLOAD_PAUSE`（`src/RequestGroupMan.cc:451`）
- 停止钩子中按结果码分派 → `COMPLETE` / `ERROR` / `STOP`（`src/RequestGroupMan.cc:270-283`）

传输层事实：JSON-RPC over HTTP **不支持**服务端通知；通知只通过 WebSocket 发送（官方文档 `doc/manual-src/en/aria2c.rst:2325-2329`、`:3814-3820`）。因此客户端收到通知后仍必须调用 `tellStatus` 等查询接口补齐状态。

RPC 入口：`/jsonrpc` 同时服务 HTTP 与 WebSocket，`/rpc` 是 XML-RPC（`src/HttpServer.cc:373-391`）。方法注册表包含 `aria2.tellStatus`、`tellActive`、`tellWaiting`、`tellStopped`、`getGlobalStat`、`system.multicall` 等（`src/RpcMethodFactory.cc:56-96`）。

### 2.4 `tellStatus` 字段与统计口径

`tellStatus` 支持 `keys` 参数做字段裁剪（`src/RpcMethodImpl.cc:998-1008`），未请求的字段不会计算/返回。`gatherProgressCommon`（`src/RpcMethodImpl.cc:620-690`）给出的核心字段：

| 字段 | 来源 | 说明 |
|---|---|---|
| `gid` | `GroupId::toHex` | 任务标识 |
| `totalLength` | `group->getTotalLength()` | 使用 `--select-file` 时是过滤后的总长 |
| `completedLength` | `group->getCompletedLength()` | 选择性下载时用 filtered completed length（`src/RequestGroup.cc:908-919`） |
| `downloadSpeed` | `group->calculateStat().downloadSpeed` | 由 `NetStat` / `SpeedCalc` 计算 |
| `connections` | `group->getNumConnection()` | HTTP 流连接数 + BT 连接数（`src/RequestGroup.cc:966-975`） |
| `uploadSpeed` / `uploadLength` | `calculateStat()` | BT 场景有意义 |
| `bitfield` / `pieceLength` / `numPieces` | `PieceStorage` / `DownloadContext` | 分片进度 |
| `followedBy` / `following` / `belongsTo` | `RequestGroup` | Metalink/BT 等自动派生任务的图关系 |

终态字段由 `gatherStoppedDownload` 补齐：`errorCode`、`errorMessage`、`totalLength`、`completedLength`、`bitfield` 等；`downloadSpeed`、`uploadSpeed`、`connections` 在终态固定返回 `"0"`（`src/RpcMethodImpl.cc:875-925`）。

速度计算：`NetStat` 持有 `SpeedCalc`，`SpeedCalc` 用 10 秒滑动窗口的 `deque<pair<Timer, bytes>>`，按时间片累计字节后计算 `bytesWindow_ * 1000 / elapsed_ms`（`src/SpeedCalc.h`、`src/SpeedCalc.cc:45`、`:70-84`）。`RequestGroup::calculateStat()` 汇总本组 `DownloadContext` 的 `NetStat`（`src/RequestGroup.cc:988-992`）；`RequestGroupMan::calculateStat()` 汇总全局（`src/RequestGroupMan.cc:900-903`）。

`getGlobalStat` 返回 `downloadSpeed`、`uploadSpeed`、`numActive`、`numWaiting`、`numStopped`、`numStoppedTotal`（`src/RpcMethodImpl.cc:1382-1395`）。

**aria2 不返回 ETA**：`tellStatus` 字段表里没有 ETA；客户端要用 `(totalLength - completedLength) / downloadSpeed` 自己算，且必须在总长已知、速度 > 0 时才成立。

### 2.5 持久化与恢复

aria2 有两套持久化，职责不同：

1. **单任务控制文件 `.aria2`**：与下载文件同目录，文件名为 `<下载文件名>.aria2`；多文件 torrent 用顶层目录名加 `.aria2`（官方文档 `doc/manual-src/en/aria2c.rst:2078-2094`）。`RequestGroup::saveControlFile()` 调用 `progressInfoFile_->save()`（`src/RequestGroup.cc:1291-1300`），BT 侧的后缀常量在 `src/DefaultBtProgressInfoFile.h:98`。默认每 60 秒保存一次，范围 0–600，进程停止时无论间隔都会保存（`src/OptionHandlerFactory.cc:122`、官方文档 `:1222-1228`）。
2. **会话文件**：`--save-session=<FILE>` 在退出时保存未完成/失败任务，重启时用 `--input-file` 读回；`--save-session-interval` 控制周期保存，默认 0 表示只在退出时保存（官方文档 `:1651-1665`、`:1681-1686`）。实现是 `SaveSessionCommand` + `SessionSerializer`（`src/SaveSessionCommand.cc:66-80`、`src/SessionSerializer.h`）。

恢复语义：控制文件存在才能续传；如果远端不支持 Range，aria2 不创建控制文件；控制文件丢失通常无法续传，除非 torrent/metalink 自带分片校验（官方文档 `:2090-2096`）。这解释了为什么 aria2 的恢复能力依赖“每个任务自己的 sidecar”，而不是中心数据库。

### 2.6 对 RDH 可借鉴

- **状态派生而非事件携带全量状态**：事件只告诉“这个 gid 变了”，查询接口按 key 返回权威字段。RDH 可以保留 `TaskState` 作为持久化事实，同时让事件只携带 `task_id + event_type + sequence`，细节由快照补。
- **按 key 裁剪响应**：`tellStatus(gid, keys)` 减少大任务列表的序列化成本。RDH 的 `task_rows` / `collect_views` 可以按视图需要裁剪，而不是每次返回完整任务对象。
- **任务图关系**：`followedBy` / `following` / `belongsTo` 对 Metalink、BT metadata、派生任务非常有用。RDH 的多文件/多源计划可以用类似字段表达“父任务 → 子文件任务”。
- **控制文件式恢复**：每个传输产物旁边放可验证的 sidecar（RDH 已有 `.part` + ETag/Last-Modified sidecar），比中心数据库记录“最后字节数”更抗崩溃。
- **全局统计与单任务统计分离**：`getGlobalStat` 只给聚合值，单任务走 `tellStatus`；避免每个任务都算全局。

### 2.7 不适合直接采用

- **内部状态过少**：aria2 没有 `VERIFYING`、`QUARANTINED`、`RETRY_WAIT` 等 RDH 必需的状态；直接套用会丢失“下载完成但校验未通过”的语义。
- **事件不带进度**：每次通知后还要一次 RPC；对几十个并发任务会产生 N 次往返。Motrix 的“通知触发 + 批量轮询”是对这个缺陷的补丁，而不是 aria2 原生能力。
- **无 ETA、无速度平滑策略暴露**：速度是 10 秒窗口的瞬时值，UI 直接展示会抖动；RDH 需要自己的采样/平滑层。
- **GID 作为唯一身份**：RDH 的任务身份是 `task_id`，还可能有多个 attempt、多个源、多个传输实例；不能把 GID 当主键。

### 2.8 许可证与使用限制

- `COPYING` 是 GNU GPL v2 文本；源码头声明 “version 2 of the License, or (at your option) any later version”，即 **GPL-2.0-or-later**（如 `src/RequestGroup.h` 头部）。另有 OpenSSL 链接例外（`LICENSE.OpenSSL`）。
- 若把 aria2 作为**独立进程**通过 JSON-RPC 调用，工程上通常视为进程边界而非链接派生；但若分发 aria2 二进制，仍需履行 GPL 源码/许可证义务。若把 `libaria2` 链接进 RDH，则整个组合作品大概率受 GPL 约束。以上是工程判断，不是法律意见。
- 本文建议 RDH **不引入 aria2 作为运行时依赖**，只借鉴其接口设计。

## 3. Motrix

### 3.1 参考模块与关键文件

Motrix 的下载核心不在 `src/main/`，而在 `src/core/`；`src/main/` 是 Electron 主进程与 IPC 壳层。这个分层本身值得注意。

| 层 | 文件 | 关键类/函数 |
|---|---|---|
| 引擎抽象 | `src/core/engine/engine-adapter.ts` | `EngineAdapter`、`CreateDownloadParams`、`DownloadResumePolicy` |
| aria2 适配 | `src/core/engine/aria2/aria2-adapter.ts` | `Aria2Adapter`、`rpcUnsubscribers`、`fanOut` |
| RPC 客户端 | `src/core/engine/aria2/aria2-rpc-client.ts` | `Aria2RpcClient`、`onDownloadStart/Pause/Stop/Complete/Error`、`multicall` |
| 轮询调度 | `src/core/engine/aria2/polling-scheduler.ts` | `PollingScheduler`、`pollOnce`、`handleNotification`、`switchMode` |
| 状态翻译 | `src/core/engine/aria2/translate.ts` | `translateStatus`、`computeEta`、`translateGlobalStat` |
| 字段裁剪 | `src/core/engine/aria2/task-status-fields.ts` | `TASK_STATUS_FIELDS` |
| 任务内存模型 | `src/core/task/task-manager.ts` | `TaskManager`、`engineIndex`、`reservedEngineGids`、`retiredEngineGids` |
| 更新发布 | `src/core/task/task-update-publisher.ts` | `TaskUpdatePublisher`、`TASK_UPDATED_COALESCE_MS = 16` |
| 事件总线 | `src/core/events/event-bus.ts`、`forward-events.ts` | `EventBus`、`subscribeForwardableEvents` |
| 持久化/恢复 | `src/core/session/session-manager.ts`、`motrix-database.ts`、`migrations/v1..v9` | `SessionManager`、`requestSave`、`startAutoSave`、`setEngineActive`、`restore` |
| 主进程壳 | `src/main/index.ts`、`src/main/ipc/events.ts` | `handlePolledTasks`、`setupEventForwarding`、`windowManager.broadcast` |
| 渲染层 | `src/renderer/hooks/use-task-list.ts`、`use-global-stats.ts` | 订阅 `TaskUpdated` / `StatsUpdated`，初次加载走 `Queries` |

### 3.2 状态模型

Motrix 对外有 10 个 `TaskStatus`（`src/shared/types/task.ts:5-26`）：

`Queued`、`FetchingMetadata`、`MetadataReady`、`Downloading`、`Finalizing`、`Seeding`、`Paused`、`Completed`、`Error`、`Removed`。

它不是直接把 aria2 的 6 个状态透传，而是做了一层翻译（`src/core/engine/aria2/translate.ts:39-70`）：

- `active` + `seeder === 'true'` + 有 `bittorrent` → `Seeding`
- `active` + `totalLength === '0'` + 有 `bittorrent` → `FetchingMetadata`
- `active` → `Downloading`
- `waiting` → `Queued`
- `paused` → `Paused`
- `complete` → `Completed`
- `error` → `Error`
- `removed` → `Removed`
- 未知值 → `Error`（保守失败）

`Finalizing`、`MetadataReady` 是应用层状态，不由 aria2 产生。任务身份也分两层：`DownloadTask`（用户看到的聚合任务）和 `TaskInstance`（每个引擎 GID 一个实例，`src/shared/types/task.ts:42-72`）。这解决了“一个磁力任务先有 metadata GID、再有真实 BT GID”的身份切换问题。

### 3.3 事件通信机制

这是 Motrix 最值得 RDH 参考的部分：

1. **aria2 WebSocket 通知只作触发**：`Aria2RpcClient` 连接 `ws://127.0.0.1:<port>/jsonrpc`（`aria2-rpc-client.ts:65`），注册 `onDownloadStart/Pause/Stop/Complete/Error`（`aria2-rpc-client.ts:490-510`）。`PollingScheduler.handleNotification` 收到通知后，只对单个 gid 调一次 `tellStatus`，然后请求一次权威轮询；它明确把通知当作 **advisory**，因为 aria2 可能在 Motrix 订阅前就已经有活动任务（`polling-scheduler.ts:119-150`）。
2. **自适应轮询**：活跃 500 ms，空闲 10 s（`polling-scheduler.ts:9-10`）。每次轮询用一个 `multicall` 同时取 `getGlobalStat`、`tellActive`、`tellWaiting(0, 1000)`（`polling-scheduler.ts:218-240`），减少往返。
3. **通知无法覆盖的场景靠轮询兜底**：BT/magnet 的 metadata 获取不会触发 `onDownloadStart`，所以空闲模式仍然轮询任务列表（`polling-scheduler.ts:210-217` 注释）。
4. **元数据分批 hydrate**：任务文件列表按 4 个一批并发补齐，避免恢复时一次性打爆文件 IO（`polling-scheduler.ts:245-257`）。
5. **快照合并**：`TaskUpdatePublisher` 是 trailing、last-wins 的 16 ms 合并器；窗口结束时调用 `taskManager.getAll()` 生成**全量快照**，通过 `EventBus` 发 `TaskUpdated`（`task-update-publisher.ts:19-27`、`:90-100`）。终态提交走 `publishNow()`，保证“先发布终态、再派发终态 occurrence”的顺序。
6. **主进程 → 渲染层**：`setupEventForwarding` 订阅 `ForwardableEvents`，再用 `windowManager.broadcast(channel, ...args)` 广播给所有窗口（`src/main/ipc/events.ts:12-40`）。渲染层 `use-task-list` 初次拉取任务列表，之后订阅 `TaskUpdated` 直接替换快照；`use-global-stats` 订阅 `StatsUpdated`。
7. **引擎活跃信号复用**：`PollingScheduler` 根据 `numActive` 切换 active/idle，并发 `EngineActiveChanged`；`SessionManager` 用它决定是否开启周期 autosave（`src/main/index.ts:1711-1718`、`session-manager.ts:1494-1512`）。

这个设计的本质是：**通知负责低延迟唤醒，轮询负责权威对账，快照负责 UI 一致性**。三者职责不混。

### 3.4 统计口径

- 单任务字节/速度直接取 aria2 `tellStatus` 字段：`totalLength`、`completedLength`、`downloadSpeed`、`uploadSpeed`、`connections`、`numSeeders` 等，字段集合在 `task-status-fields.ts` 中固定裁剪。
- ETA 由客户端计算：`remaining = totalLength - completedLength`；`speed === 0 || remaining <= 0` 返回 0，否则 `round(remaining / speed)`（`translate.ts:219-231`）。这与 aria2 不返回 ETA 的事实一致。
- 全局统计来自 `getGlobalStat`，翻译成 `GlobalStats{totalDownloadSpeed, totalUploadSpeed, activeTasks, waitingTasks, stoppedTasks}`（`src/shared/types/stats.ts`、`translateGlobalStat`）。
- 速度历史由 UI 侧 `TaskSpeedHistoryStore` 保留最近 60 个采样点，只在 `FetchingMetadata` / `Downloading` / `Finalizing` / `Seeding` 状态记录，终态补一个 0 点（`src/core/stats/task-speed-history-store.ts:5-60`）。
- 长期累计流量由 `TransferStatsService` 对 aria2 全局速度做梯形积分，按时间桶落库；它不是逐任务统计，而是进程级估算（`src/core/stats/transfer-stats-service.ts:120-300`）。

### 3.5 持久化与恢复

Motrix 的持久化不是“把 aria2 的 session 文件换个地方”，而是 **SQLite 元数据 sidecar + aria2 自身 session** 的双层结构：

- SQLite 表：`tasks`（用户任务聚合）与 `task_instances`（每个引擎 GID 一个实例），迁移 v1–v9（`src/core/session/migrations/v1.ts:51-130`、`motrix-database.ts:331-421`）。`tasks.agg_status` 有 CHECK 约束，枚举与 `TaskStatus` 对齐（`v1.ts:70-80`）。
- 写路径：`requestSave()` 做 50 ms trailing debounce，把同一 IPC tick 的批量变更折叠成一次 SQLite 事务（`session-manager.ts:243-249`、`:1455-1485`）。
- 周期保存：`startAutoSave(interval)` 只在引擎活跃时 arm；`setEngineActive(false)` 时先 flush 一次再停表，避免空闲时反复重写整段历史（`session-manager.ts:1488-1530`）。
- 终态 durability：完成/失败/隔离等离散状态走 `persistTask` / `persistTaskWithOccurrence` 的强一致路径，不依赖周期 autosave（`src/main/index.ts:1260-1285`）。
- 恢复：`restore()` 明确以 **aria2 为生命周期事实源**，`motrix.db` 只是身份/关系 sidecar；遍历 aria2 活 GID，用 `task_instances.gid` 找父任务，找不到的 DB 行视为 orphan；同时处理重复 GID、GID 交换、保留 GID、已退役 GID 等竞态（`session-manager.ts:847-860`、`task-manager.ts:27-45`）。
- 恢复后的任务状态不是简单信任 DB，而是与 aria2 的 active/waiting/stopped 行做合并；已完成的 direct 任务、magnet metadata 行、media segment 行会被驱逐或转为终态（`session-manager.ts:1020-1250`）。

这里最值得借鉴的是两个“防幽灵任务”机制：

- `reservedEngineGids`：调用方预留 GID 后、任务尚未正式发布前，轮询看到的该 GID 不会被当成 orphan 收养（`task-manager.ts:19-27`、`:88-120`）。
- `retiredEngineGids`：任务被删除/换 GID 后，旧 GID 在进程内保留一段负缓存，避免一个晚到的轮询快照把旧 GID 重新收养成新任务（`task-manager.ts:28-36`）。

### 3.6 对 RDH 可借鉴

- **通知 + 轮询对账**：不要假设 WebSocket 通知不丢、不乱序、覆盖所有状态。通知只触发单任务同步，周期性权威快照负责最终一致。RDH 已有 `refresh` / `resync` 概念，可把这条固化成协议。
- **自适应节奏**：有活跃任务时高频，空闲时低频；不要固定 1 Hz 全量重读，也不要在空闲时继续轮询。
- **全量快照 + trailing 合并**：任务状态变化往往是突发批量（批量添加、批量暂停），16 ms 窗口把 N 次发布折叠成一次 `getAll()` 快照，避免前端收到 N 帧。RDH 的 `TaskUpdatePublisher` 式合并可以直接借鉴。
- **身份分层**：`DownloadTask` vs `TaskInstance` 的双层身份，适合 RDH 的“一个计划任务包含多个文件/多个源/多个 attempt”场景。
- **终态先 durable 再 publish**：避免 UI 显示 Completed 但重启后回滚。RDH 已有“state transition + event 同事务”的基础，应保持这个顺序。
- **GID 预留/退役负缓存**：如果 RDH 未来接入外部引擎或异步任务 ID，这套防重复收养机制很值得抄架构（不是抄代码）。

### 3.7 不适合直接采用

- **Electron/React 的 IPC + 全量快照**：RDH 是本地 FastAPI + WebSocket，不需要 Electron 的 `windowManager.broadcast` 层；但“主进程拥有状态、渲染层只读快照”的原则可以保留。
- **每 16 ms 全量 `getAll()`**：任务数到几千时，全量快照的序列化和前端 diff 成本会上升；RDH 应保留全量快照作为对账基线，同时支持按 `task_id` 的增量事件。
- **500 ms 全量 `tellActive + tellWaiting(0, 1000)`**：任务多时仍是 O(N)；RDH 应优先用事件 + 单任务查询，周期轮询只做对账。
- **aria2 专属的 GID 语义**：RDH 的任务 ID 是 `task_id`，传输 attempt 是另一层；不要把 GID 当主键，也不要把 aria2 的 session/control file 逻辑照搬。
- **SQLite sidecar 的复杂度**：Motrix 为了处理 GID 切换、重复、orphan、media segment 写了大量补偿逻辑；RDH 应尽量让 `task_id` 稳定，减少“身份切换”场景。

### 3.8 许可证与使用限制

- Motrix 源码是 **MIT**（`LICENSE`、`package.json:14`）。
- 但桌面发行版捆绑的 `aria2c` 是 **GPL-2.0-or-later**（`THIRD_PARTY_NOTICES.md:100-112`），并且仓库还包含许可为 `NOASSERTION` 的图标/字体等第三方资产（`THIRD_PARTY_NOTICES.md` 开头及图标章节）。因此“Motrix 是 MIT”只适用于其自写源码，不代表整个发行包都是 MIT。
- 对 RDH 的启示：可以借鉴 MIT 项目的架构与接口设计；若复制任何代码，必须保留版权与许可声明；不要复制 Motrix 的第三方图标/字体资产。

## 4. rclone

### 4.1 参考模块与关键文件

| 层 | 文件 | 关键类型/函数 |
|---|---|---|
| 异步 Job | `fs/rc/jobs/job.go` | `Job`、`Jobs`、`NewJob`、`getAsync`、`getGroup`、`rcJobStatus`、`rcJobList`、`rcJobStop` |
| RC HTTP 服务 | `fs/rc/rcserver/rcserver.go` | `handlePost`、`Prefer: respond-async`、`x-rclone-jobid`、202 响应 |
| 全局统计 | `fs/accounting/stats.go` | `StatsInfo`、`RemoteStats`、`calculateTransferStats`、`eta`、`averageLoop` |
| 统计分组 | `fs/accounting/stats_groups.go` | `core/stats`、`core/transferred`、`core/group-list`、`WithStatsGroup` |
| 单传输记账 | `fs/accounting/accounting.go`、`transfer.go`、`transfermap.go` | `Account`、`Transfer`、`TransferSnapshot`、`averagePeriod = 16` |
| RC 选项 | `fs/rc/rc.go` | `JobExpireDuration`（默认 60s）、`JobExpireInterval`（默认 10s） |

### 4.2 状态模型：Job 不是状态机，是生命周期记录

rclone 的 `Job` 没有 `status` 枚举，只有布尔与时间戳（`fs/rc/jobs/job.go:33-56`）：

- `ID`、`ExecuteID`、`Group`、`StartTime`、`EndTime`
- `Error`、`Finished`、`Success`、`Duration`
- `Output`（同步调用的返回值）
- `Stop func()`、`listeners`

`Job.finish()` 设置 `EndTime`、`Duration`、`Output`、`Error`、`Success`、`Finished`，并异步通知 listener（`job.go:61-92`）。因此外部看到的是三态：**运行中 / 已结束且成功 / 已结束且失败**；没有“暂停”“重试中”等业务状态。业务状态属于具体 rc 调用（例如 sync 的统计），不属于 Job。

### 4.3 事件通信机制：异步 Job + 轮询，而不是推送

rclone 的 RC 是 HTTP JSON-RPC 风格，没有服务端推送。长任务通过 `_async` 与 HTTP 请求生命周期解耦：

- 每个 rc 调用都创建一个 `Job`（`NewJob`，`job.go:260-320`）。
- `getAsync()` 解析 `_async`；为 true 时把 `ctx` 换成 `context.Background()`，切断与当前 HTTP 请求的取消/超时关联（`job.go:229-245`）。
- async 分支用 `go job.run(ctx, fn, in)` 后台执行，立即返回 `{jobid, executeId}`；同步分支直接执行并返回 `output`（`job.go:293-310`）。
- `rcserver` 支持 `Prefer: respond-async`，等价于 `_async=true`，并返回 HTTP 202 + `Preference-Applied: respond-async` + `x-rclone-jobid`（`fs/rc/rcserver/rcserver.go:269-307`）。
- 查询侧：`job/status`、`job/list`、`job/stop`、`job/stopgroup`（`job.go:350-460`）。`job/list` 返回 `jobids`、`runningIds`、`finishedIds`、`executeId`。
- 清理：完成的 job 默认 60 秒后过期，后台每 10 秒扫描一次（`fs/rc/rc.go:84-90`、`job.go:162-185`）。job 只存在内存，重启即丢失；`executeId` 每次启动变化，job id 从 1 重新开始（`job.go:122-130`、官方文档 `docs/content/rc.md:385-390`、`:1495`）。

**关键点**：`job/status` 的 `output` 是“如果同步调用会返回的结果”，不是实时进度。长任务的进度需要另一个接口。

### 4.4 统计口径：Job 生命周期与 Stats 进度分离

rclone 把进度放在 `fs/accounting`，按 **stats group** 组织，而不是塞进 `Job`：

- 每个 rc 调用默认属于 `job/<id>` 组；可以用 `_group` 自定义组名（`job.go:218-228`、官方文档 `docs/content/rc.md:599-611`）。
- `core/stats` 可以查全局汇总，也可以查 `group=job/<id>` 的单作业统计（`fs/accounting/stats_groups.go:74-110`）。
- `StatsInfo.RemoteStats` 返回：`bytes`、`errors`、`fatalError`、`retryError`、`checks`、`transfers`、`deletes`、`deletedDirs`、`updatedDirs`、`renames`、`listed`、`elapsedTime`、`totalBytes`、`totalChecks`、`totalTransfers`、`transferTime`、`speed`、`eta`，以及 `transferring` / `checking` 数组（`fs/accounting/stats.go:110-160`）。
- `totalBytes` 的计算避免重复计数：`transferQueueSize + bytes + transferringBytesTotal - transferringBytesDone`（`stats.go:322-338`）。
- `eta` 只有在 `total > 0 && size >= 0 && rate > 0` 时返回，否则 `nil`；并对 int64 溢出做上界保护（`stats.go:262-285`）。
- 速度是 1 秒采样、最多 16 个周期的指数滑动平均：`avg = (instant + (period-1)*avg) / period`（`stats.go:345-375`、`fs/accounting/accounting.go:101`）。
- `core/transferred` 只保留最近 100 个完成传输（`MaxCompletedTransfers = 100`，`stats.go:29`）；`TransferSnapshot` 字段为 `name/size/bytes/checked/what/started_at/completed_at/error/group/srcFs/dstFs`（`fs/accounting/transfer.go:13-30`）。

### 4.5 持久化与恢复

rclone 在 RC 层**不做作业持久化**：

- `Jobs.jobs` 是 `map[int64]*Job` 内存表（`job.go:122-127`）；完成的 job 过期即删。
- 重启后 `executeId` 变化、job id 从 1 开始，无法用旧 jobid 查询旧作业。
- 恢复能力来自具体后端/文件系统：例如 `--partial-suffix` 控制临时文件后缀（`fs/config.go:575-578`），copy/sync 通过比较源/目标重新计算差异；没有“断点恢复整个 rc 作业”的机制。
- 因此 rclone 的定位是“可重跑的批处理”，不是“可恢复的下载管理器”。

### 4.6 源码与文档的两处不一致（已静态核对）

这是调研中值得记录的细节，避免 RDH 照文档实现错误契约：

1. **`job/status` 的 `progress` 字段**：官方文档 `docs/content/rc.md:1517` 声称返回 `progress`；但 `Job` 结构体（`fs/rc/jobs/job.go:33-56`）没有该字段，`rcJobStatus` 只是 `rc.Reshape(&out, job)`（`job.go:374-390`）。当前源码不会返回 `progress`。
2. **`core/transferred` 的 `jobid` 字段**：文档 `docs/content/rc.md:1300` 声称每个完成传输包含 `jobid`；但 `TransferSnapshot`（`fs/accounting/transfer.go:13-30`）没有 `JobID`，`Transferred()` 直接返回 snapshot（`stats.go:537-550`）。当前源码不会返回 `jobid`。

结论：rclone 的真实用法是 **`job/status` 看生命周期，`core/stats?group=job/<id>` 看进度**；不要依赖文档里未实现的字段。

### 4.7 对 RDH 可借鉴

- **异步 job 契约**：提交返回 `job_id`，客户端用 status/list/stop 查询，不把长任务绑在 HTTP 请求上。RDH 的 `ExecutionManager` + `studio_jobs` 已经接近这个模型，可补齐“job/status 返回 output/error/耗时”的统一视图。
- **生命周期与进度分离**：Job 只回答“是否结束、成功/失败、耗时、输出”；进度由 stats/事件总线回答。RDH 应保持 `TaskState`（生命周期）与 `TASK_PROGRESS`（进度）两条通道。
- **按 job 分组统计**：每个作业一个 stats group，既能查单作业，也能查全局汇总。RDH 可以用 `job_id` / `plan_id` / `source_id` 三个维度做 group。
- **未知 ETA 返回 null**：不伪造进度；总长未知或速度为 0 时明确返回“未知”。RDH 的 `ProgressUpdate.fraction` 已经采用这个原则。
- **异步取消要等待收敛**：`job.Stop` 取消 context 并等待 `ctx.Done()`（`job.go:277-285`），避免“返回已停止但后台还在写”。RDH 的 stop 也应等待在途传输退出或明确标记“停止中”。
- **panic 隔离**：`Job.run` 捕获 panic 并转成错误，不把堆栈返回给调用方（`job.go:105-119`）。RDH 的 worker 线程也应捕获未预期异常并落任务失败，而不是让整个作业静默消失。

### 4.8 不适合直接采用

- **无持久化/无恢复**：rclone 的 job 过期即丢，重启不可查；RDH 需要 SQLite 事实源和跨重启恢复，不能照搬。
- **纯轮询、无推送**：rclone RC 没有 WebSocket；RDH 已有 WebSocket 通道，应保留推送 + 快照对账，而不是退回轮询。
- **统计粒度偏粗**：`core/stats` 是聚合统计，`core/transferred` 只有最近 100 条；RDH 需要每任务、每文件、每 attempt 的细粒度事实。
- **Go 的 context/goroutine 模型**：`_async` 用 `context.Background()` 切断请求生命周期，这在 Go 里自然；RDH 是线程池 + SQLite，要用“作业线程 + stop_event + 数据库状态”实现同等语义。

### 4.9 许可证与使用限制

- rclone 是 **MIT**（`COPYING` 首段为 MIT 文本）。复制代码需保留版权与许可声明；本文只借鉴架构，不复制代码。

## 5. 横向对比

| 维度 | aria2 | Motrix | rclone |
|---|---|---|---|
| **状态模型** | 引擎内部仅 `WAITING`/`ACTIVE` + `pauseRequested` 标志；终态由 `DownloadResult.result` 派生；对外 6 态 `active/waiting/paused/complete/error/removed` | 对外 10 态 `TaskStatus`；aria2 6 态经 `translateStatus` 派生 `Seeding`/`FetchingMetadata`；应用层另有 `Finalizing`/`MetadataReady`；`DownloadTask` + `TaskInstance` 双层身份 | `Job` 无状态枚举，仅 `Finished`/`Success` 布尔 + 时间戳；业务状态属于具体 rc 调用 |
| **任务标识** | `gid`；`followedBy`/`following`/`belongsTo` 表达派生关系 | `motrix_id` + 每个引擎 GID 的 `instance_id`；GID 预留/退役负缓存防重复收养 | `executeId + jobid`；`executeId` 重启变化，jobid 从 1 开始 |
| **事件机制** | 引擎 `Notifier` → `WebSocketSessionMan`；WebSocket 通知只带 `gid`；HTTP JSON-RPC 不支持通知；进度靠客户端再查 `tellStatus` | aria2 WS 通知触发单任务同步；500ms/10s 自适应轮询 `multicall` 对账；16ms trailing 合并全量快照 → EventBus → IPC → renderer | 无推送；`_async` 后台 goroutine + `job/status` 轮询；`Prefer: respond-async` 返回 202 |
| **统计口径** | 单任务 `tellStatus`：`totalLength/completedLength/downloadSpeed/connections`；10s 滑动窗口速度；全局 `getGlobalStat`；**无 ETA** | 单任务直接取 aria2 字段；ETA = remaining/speed；全局 `getGlobalStat`；UI 保留 60 点速度历史；长期流量用全局速度积分估算 | `core/stats`：`bytes/totalBytes/speed/eta/transfers/transferring[]`；1s 采样 + 16 周期 EWMA；`totalBytes` 防重复计数；`core/transferred` 最近 100 条 |
| **持久化** | 每任务 `.aria2` 控制文件（默认 60s 保存）；`--save-session` + `--input-file` 会话文件；无中心数据库 | SQLite `tasks` + `task_instances`（迁移 v1–v9）；50ms debounce 写；周期 autosave 仅在引擎活跃时运行；终态走强一致写 | RC 作业只在内存；无作业持久化；`--partial-suffix` 等后端临时文件机制 |
| **恢复** | 控制文件存在才能续传；控制文件丢失通常不可续传（除非 torrent/metalink 分片校验）；session 文件靠 `--input-file` 重放 | `restore()` 以 aria2 为生命周期事实源，DB 为身份 sidecar；处理 orphan、重复 GID、GID 交换、media segment；恢复后与 active/waiting/stopped 合并 | 无作业级恢复；靠重跑 + 后端差异比较/临时文件；重启后旧 jobid 不可查 |
| **许可证** | GPL-2.0-or-later（源码头；`COPYING` 为 GPLv2 文本）；OpenSSL 例外 | 自写源码 MIT；捆绑 aria2 GPL-2.0-or-later；部分第三方资产 `NOASSERTION` | MIT |
| **对 RDH 的定位** | 接口与状态派生参考；不作为运行时引擎 | 最接近 RDH 形态的“通知 + 轮询 + 快照 + SQLite”参考 | 异步 Job 契约 + 生命周期/进度分离参考 |

## 6. 对 RDH 的架构建议

> **边界声明**：本章只借鉴三个项目的架构与接口设计，**不复制第三方代码**；**不把 RDH 引擎换成 aria2**。RDH 的 `TaskState`、SQLite manifest、`TransferAdapter` 仍是事实源与执行核心。

### 6.0 先对齐 RDH 当前状态

调研过程中，RDH 工作树里的实时进度骨架已经发生了一次升级（`src/researchdatahub/api/ws.py` 从“每秒重读 SQLite 全量快照”改为“事件驱动 + 快照对齐 + 断线回放”）。因此本章不是“从零设计”，而是**在现有骨架上校准口径、补强弱点**。当前已有的关键件：

- `src/researchdatahub/progress/events.py`：`ProgressEvent`、`EventType`、`EventBroker`、`Subscription`、`events_since`、`live_snapshot`。
- `src/researchdatahub/progress/recorder.py`：`ProgressRecorder`，250 ms 进度采样、1 s 速度事件、EWMA、ETA。
- `src/researchdatahub/progress/journal.py`：只把生命周期事件批量写 `progress_events`，进度事件不落库。
- `src/researchdatahub/api/runner.py`：每个作业一个守护线程，`new_progress_recorder(job_id=...)`，把 `recorder.on_transfer` 注入传输适配器。
- `src/researchdatahub/scheduler/worker.py`：`_notify("task_started"/"file_completed"/"validation_*"/"task_completed"/"task_failed")`；`_notify` 吞掉进度旁路异常，不影响下载。
- `src/researchdatahub/scheduler/source_isolation.py`：按数据源隔离执行域，发 `source.worker.updated` / `source.queue.updated` / `source.speed.updated` / `source.rate_limited` / `source.health.updated`。
- `src/researchdatahub/api/ws.py`：快照 + `?since=` 回放 + 5 s heartbeat + 15 s 对账。
- `src/researchdatahub/manifest/schema.py:401-414`：`progress_events` 表（schema v5）。
- `src/researchdatahub/studio/store.py:69-77`、`manifest/schema.py:330-341`：`studio_jobs` 控制面记录。

这套结构与 Motrix 的“事件触发 + 快照对账”、rclone 的“Job 生命周期与 Stats 分离”方向一致。下面只写**还需要校准的地方**。

### 6.1 事件总线：事实、投影、回放三层分开

建议把三层职责写死，避免后续又退化成“事件里塞全量任务对象”：

| 层 | 职责 | RDH 落点 |
|---|---|---|
| 事实层 | 传输/状态机产生不可变事实 | `transfer/base.py` 的 `ProgressUpdate`、`scheduler/worker.py` 的 state transition |
| 投影层 | 采样、合并、计算速度/ETA、维护 live | `progress/recorder.py` |
| 回放层 | 序号、日志、快照、断线补齐 | `progress/events.py`、`progress/journal.py`、`api/ws.py` |

事件信封建议保持现有字段：`event_id`、`event_type`、`task_id`、`plan_id`、`job_id`、`source_id`、`request_id`、`timestamp`、`sequence`、`payload`。这正是 RDH 已经采用的形状，也与 Motrix 的 `TaskUpdated`/`StatsUpdated` 和 rclone 的 stats group 维度可对齐。

发布规则：

- **传输层只产生事实**：`on_progress` 可以每 chunk 调，但事件总线不能每 chunk 发。RDH 的 `ProgressRecorder` 已经做 250 ms 采样，保留。
- **生命周期立即发布**：`task.started`、`task.completed`、`task.failed`、`task.validation.*` 不可被采样窗口吞掉；RDH 的 `LIFECYCLE_TYPES` 已经区分。
- **进度事件可合并**：同一 `task_id` 的 `task.progress` 只保留最新值；不要把所有历史进度都塞进订阅队列。
- **慢客户端隔离**：有界队列满时，生命周期事件优先保留，进度事件可丢。RDH 的 `Subscription` 已有此逻辑，但当前“队列满时丢弃新进度、保留旧进度”（`progress/events.py:134-148`）会让客户端停留在更旧的进度上；建议改成**按 task_id 替换最新进度**，或至少丢弃队列中最旧的进度事件，而不是丢弃新事件。
- **序号只增**：`EventBroker` 启动时用 journal 的 `MAX(sequence)` 续接（`events.py:166-172`），保证同一安装跨重启可比较。保留。
- **跨进程**：当前 `EventBroker` 是进程内总线；如果 RDH 未来把 worker 拆成独立进程，需要换成 SQLite/Redis/NATS 等跨进程 broker。现阶段不要提前引入。

### 6.2 进度采样与合并：修正“按回调做 EWMA”的口径

RDH 当前 `ProgressRecorder.on_transfer` 的速度算法是：

```text
elapsed = now - last_monotonic
delta   = bytes_written - last_bytes
instant = delta / elapsed
speed   = 0.35 * instant + 0.65 * speed
```

（`progress/recorder.py:160-190`）

这有两个可改进点：

1. **EWMA 权重应按时间，而不是按回调次数**。传输回调频率随 chunk 大小、网络抖动变化；同样 0.35 的权重，在 1 KB chunk 和 1 MB chunk 下平滑程度完全不同。建议二选一：
   - 固定采样：每 250 ms 由采样线程计算一次 `delta/elapsed`，再做 EWMA（类似 rclone 的 1 s 采样 + 16 周期 EWMA，`fs/accounting/stats.go:345-375`）；
   - 时间加权：`alpha = 1 - exp(-elapsed / tau)`，`tau` 取 1–2 s。这样回调再密也不会把速度“锁死”在瞬时值上。
2. **恢复下载的起始字节会污染速度**。`ProgressUpdate.bytes_written` 在续传时从 `start_offset` 开始（`transfer/base.py:1121`、`:1203`、`:1325`），而 `_LiveTask.last_bytes` 初始为 0（`progress/recorder.py:40-60`）。第一次回调的 `delta` 会包含整个已续传前缀，导致瞬时速度尖峰，并把 `avg_speed_bps` 抬高。建议在 `task_started` 或首次 `on_transfer` 时用 `start_offset` 初始化 `last_bytes`，并区分两个计数器：
   - `completed_bytes`：用于 `fraction` 和 ETA（包含续传前缀）；
   - `session_bytes`：本次 attempt 新写入字节，用于 `speed_bps` / `avg_speed_bps`。

其他口径建议：

- **ETA**：只在 `expected_bytes > 0` 且 `speed_bps > 0` 时给数值，否则 `None`（RDH 已是如此，`recorder.py:64-90`）。聚合 ETA 只有在所有子任务总长已知且队列中无未知任务时才给，否则显示“未知”，不要拿已完成任务的平均速度外推。
- **总字节**：`completed_bytes` 必须单调递增；重试时如果 `.part` 保留，重新从 `start_offset` 开始，不能把上一次 attempt 的字节重复累加。建议以“每次 attempt 的 baseline + 当前写入”计算，并在 attempt 切换时发布 `task.retry.started`。
- **终态粘性**：`Completed` / `Failed` / `Cancelled` / `Quarantined` 一旦发布，后续任何迟到事件都不能把状态改回去；RDH 的 `TaskState` 终态不可转换已经保证，事件层也要丢弃迟到进度。
- **速度归零**：任务进入 PAUSED / RETRY_WAIT / VERIFICATION 时，实时速度应显式归零，而不是保留最后值。Motrix 的 `task-speed-history-store` 在离开记录状态时补 0 点（`src/core/stats/task-speed-history-store.ts:20-40`），可以借鉴。

### 6.3 Snapshot + Event Replay：当前实现是对的，watermark 需要收紧

RDH 当前 `api/ws.py` 的帧协议是：

- `snapshot {seq, snapshot, tasks, views, live}`
- `events {seq, events[]}`
- `heartbeat {seq}`
- `error {message}`

连接建立时先发快照，再按 `?since=` 回放；之后只推事件，15 s 补一次快照对账。这比“每秒重读整库”前进了一大步，方向正确。但有一个**顺序/水位问题**需要明确：

- `_send_snapshot` 里的 `seq` 取的是 `bus.sequence`（当前最新序号，`api/ws.py:163-170`）。
- 随后 `progress_events_since(since)` 回放的是 `sequence > since` 的历史事件，但 `_send_events` 又把帧的 `seq` 写成当前 `bus.sequence`（`api/ws.py:129-137`）。
- 如果客户端把快照的 `seq = N` 当作“我已经看到 N”，那么随后回放的 `sequence <= N` 的事件会被当成旧事件丢弃；如果客户端不按 seq 过滤，又可能把回放事件重复应用。仅靠 `event_id` 去重只能解决重复，解决不了“快照之后又收到更旧事件”的语义冲突。

建议二选一（按实现成本排序）：

1. **先回放、后快照**：连接时先发 `events`（`since+1 .. current`），再发 `snapshot {seq: current}`。客户端先把历史事件应用到本地，再用快照覆盖对齐；快照是最终权威，回放只负责补齐断线期间的生命周期。
2. **快照携带 `replay_through`**：`snapshot {seq: current, replay_through: current}`，客户端明确“先应用 `sequence <= replay_through` 的回放事件，再以快照为准”；后续 live 事件只接受 `sequence > current`。

另外建议：

- **缺口检测**：`events_since` 已返回 `gap`（`events.py:203-210`）；`api/ws.py` 当前没有使用这个布尔值。若 `since` 早于内存最旧序号，应直接发 `snapshot {resync: true}`，不要尝试拼接不完整的历史。
- **回放只回放生命周期**：`ProgressJournal` 只写 `LIFECYCLE_TYPES`（`journal.py:60-70`），这是正确的；实时字节数由快照的 `live` 叠加给出，不要试图回放每一条进度。
- **对账快照不承担进度更新**：15 s 的全量快照只用于最终一致性和修正漂移；进度仍应由事件驱动，否则任务多时又会退化成高频读库。
- **客户端去重**：按 `event_id` 去重、按 `sequence` 排序；收到 `resync` 时丢弃本地增量状态，直接替换快照。

### 6.4 任务生命周期与 API 请求分离

RDH 已经有正确的骨架：`ExecutionManager` 为每个作业开守护线程，`studio_jobs` 记录控制面状态，HTTP 层只做控制面（`api/runner.py:1-20`、`:200-275`）。建议把契约补齐成 rclone 式的 `job` 视图：

- **提交即返回**：`POST` 启动作业返回 `job_id` + `accepted`，不等下载完成；长任务不绑定请求超时/断开。
- **查询**：`job/status` 返回 `state`、`error`、`created_at`、`updated_at`、`plan_id`、`acquisition_plan_id`，以及可选的 `summary`（完成/失败/未完成计数）。RDH 的 `JobRecord` 已有前几项（`studio/store.py:69-77`），可加计数。
- **列表/停止**：`job/list`、`job/stop`；`stop` 只请求停止，等 runner 收敛后再把 `studio_jobs.state` 标成 `PAUSED` 或 `FAILED`，不要“接口返回成功但后台还在写”。
- **重启恢复**：进程重启后，`studio_jobs` 中 `RUNNING`/`PENDING` 的行是“控制面孤儿”；应标记为 `INTERRUPTED` 或交给 `release_expired + run` 继续，不能直接当 `COMPLETED`。RDH 的 runner 文档已经说明“入队是数据库状态转换，不是内存队列”，应继续坚持。
- **终态 durability 先于发布**：任务进入 `COMPLETED` / `FAILED` / `QUARANTINED` 时，先在 manifest 事务里写任务状态与事件，再向 EventBroker 发布终态；否则客户端可能先看到 Completed，重启后回滚。
- **异常隔离**：worker 线程的未预期异常必须转成任务级 `FAILED` 并落库，不能让守护线程静默消失（参考 rclone `Job.run` 的 panic 捕获，`fs/rc/jobs/job.go:105-119`）。

### 6.5 多源聚合：按 source_id 分组，全局只做求和与去重

RDH 的 `SourceIsolatedRunner` 已经按数据源隔离线程组、传输实例、熔断与限流（`scheduler/source_isolation.py`），并发布 `source.*` 事件。建议把聚合口径固定为：

- **单任务**：`task.progress` / `task.speed.updated` 只描述一个 `task_id`；`source_id` 是维度，不是聚合键。
- **单数据源**：`source.speed.updated` 应是该源当前活跃任务的**速度和**，而不是“刚完成一个任务的字节数”。当前 `source_isolation.py:717-724` 的 payload 是 `bytes_transferred` + `outcome`，更像“完成计数”，建议补充 `active_tasks`、`speed_bps`、`queue_depth`、`rate_limited`。
- **全局**：`global_speed = Σ source_speed`，`global_active = Σ source_active`；不要把已完成任务的累计字节当成速度，也不要把重试/续传的前缀重复计入。
- **ETA**：单任务 ETA 由 `remaining / speed` 计算；全局 ETA 只在所有活跃任务都有 `expected_bytes` 时给出，否则 `None`。
- **数据源健康**：`source.health.updated` 应携带 `circuit_open`、`paused`、`last_error`、`consecutive_failures`；路线回退（例如 CDS 回退）应发独立事件，便于 UI 解释“为什么换源”。
- **身份去重**：`task_id` 是唯一任务身份；一个任务多个 attempt/多个源时，用 `attempt` 或 `instance_id` 区分，不要把同一 `task_id` 的多次进度相加。

### 6.6 建议的落地映射

| RDH 位置 | 借鉴对象 | 动作 |
|---|---|---|
| `progress/events.py` | Motrix `EventBus` + rclone stats group | 保留现有信封；补 `resync` 语义；订阅队列改成“进度按 task 替换、生命周期 FIFO” |
| `progress/recorder.py` | Motrix `PollingScheduler` + rclone `StatsInfo.averageLoop` | 固定采样/时间加权 EWMA；分离 `completed_bytes` 与 `session_bytes`；补 `source_id` 聚合 |
| `api/ws.py` | Motrix `TaskUpdatePublisher` + rclone `job/status` | 修正 snapshot/replay watermark；缺口直接 resync；15 s 对账保留 |
| `scheduler/worker.py` | Motrix `SessionManager` 终态路径 + rclone `Job.run` | 终态先落库再发布；异常转任务失败；停止要等待收敛 |
| `api/runner.py` / `studio_jobs` | rclone `_async` job | 补 `job/status` 视图、`job/list`、`job/stop`；重启标记 `INTERRUPTED` |
| `scheduler/source_isolation.py` | rclone stats group + Motrix `EngineActiveChanged` | 每源速度/队列/健康聚合；全局只求和；不要重复计字节 |

### 6.7 明确不要做的四件事

1. **不要把 RDH 引擎换成 aria2**：aria2 的状态模型缺少 `VERIFYING` / `QUARANTINED` / `RETRY_WAIT`，也无法表达 RDH 的科研完整性校验与交付语义。
2. **不要复制第三方代码**：包括 aria2 的 C++、Motrix 的 TypeScript、rclone 的 Go；只借鉴接口、状态划分、统计口径与恢复策略。
3. **不要让事件总线成为事实源**：SQLite manifest 仍是任务状态的唯一事实源；EventBroker 只是进程内投影，崩溃后必须能从 manifest + 快照恢复。
4. **不要用固定 1 Hz 全量读库代替事件**：任务多时读放大严重；事件驱动 + 周期对账才是可持续方案。

## 7. 证据清单

### 7.1 克隆记录

| 项目 | 克隆路径 | commit | commit 日期 | 方式 |
|---|---|---|---|---|
| aria2 | `/tmp/rdh-research-aria2` | `9e7273583f83e881e3ec067b523ba88724088d2f` | 2026-06-25 | `git clone --depth 1` |
| Motrix | `/tmp/rdh-research-motrix` | `4fec575a8c18b448e131e6f30ded9ec00096ff55` | 2026-11-29 | `git clone --depth 1` |
| rclone | `/tmp/rdh-research-rclone` | `311d5270607240dac5774f0a7dd727ca5c02f943` | 2026-11-26 | `git clone --depth 1` |

> Motrix 的 commit 日期与调研日期相同，说明克隆到的是当时最新 master；结论绑定该 commit，不保证后续版本不变。

### 7.2 实际读过的源码文件

**aria2**

- `src/RequestGroup.h`、`src/RequestGroup.cc`：`State` 枚举、`pauseRequested_`、`getCompletedLength`、`getNumConnection`、`calculateStat`。
- `src/RequestGroupMan.cc`：`notifyDownloadEvent`、pause/start/complete/error/stop 触发点、`calculateStat`。
- `src/RpcMethodImpl.cc`、`src/RpcMethodImpl.h`：`TellStatusRpcMethod::process`、`gatherProgressCommon`、`gatherStoppedDownload`、`GetGlobalStatRpcMethod::process`、字段常量。
- `src/RpcMethodFactory.cc`：RPC 方法与通知注册表。
- `src/RpcRequest.h`：RPC 请求模型。
- `src/WebSocketSessionMan.cc`、`src/WebSocketSessionMan.h`：通知方法名、`onEvent`、`addNotification`。
- `src/Notifier.h`、`src/Notifier.cc`：`DownloadEventListener`。
- `src/HttpServer.cc`：`/jsonrpc`、`/rpc` 路由。
- `src/NetStat.h`、`src/NetStat.cc`、`src/SpeedCalc.h`、`src/SpeedCalc.cc`：10 秒滑动窗口速度。
- `src/DownloadResult.h`：终态字段。
- `src/SaveSessionCommand.cc`、`src/SessionSerializer.h`、`src/DefaultBtProgressInfoFile.h`、`src/OptionHandlerFactory.cc`：控制文件与会话持久化。
- 官方文档：`doc/manual-src/en/aria2c.rst`（RPC、`tellStatus`、控制文件、`save-session`、WebSocket 通知）。

**Motrix**

- `src/core/engine/engine-adapter.ts`：`EngineAdapter`、`CreateDownloadParams`、`DownloadResumePolicy`。
- `src/core/engine/aria2/aria2-adapter.ts`：`Aria2Adapter`、通知 fan-out。
- `src/core/engine/aria2/aria2-rpc-client.ts`：WebSocket 连接、`onDownload*`、`multicall`。
- `src/core/engine/aria2/polling-scheduler.ts`：500 ms/10 s、`pollOnce`、`handleNotification`、`switchMode`。
- `src/core/engine/aria2/translate.ts`、`task-status-fields.ts`：状态翻译、ETA、字段裁剪。
- `src/core/task/task-manager.ts`、`task-update-publisher.ts`：身份索引、预留/退役 GID、16 ms 合并。
- `src/core/events/event-bus.ts`、`forward-events.ts`、`src/main/ipc/events.ts`：EventBus、可转发事件、IPC 广播。
- `src/core/session/session-manager.ts`、`motrix-database.ts`、`migrations/v1.ts`：SQLite 持久化、50 ms debounce、autosave、restore。
- `src/core/stats/task-speed-history-store.ts`、`transfer-stats-service.ts`：速度历史、长期流量估算。
- `src/main/index.ts`：`handlePolledTasks`、PollingScheduler 装配、autosave 开关。
- `src/renderer/hooks/use-task-list.ts`、`use-global-stats.ts`：渲染层订阅与刷新。
- `LICENSE`、`package.json`、`THIRD_PARTY_NOTICES.md`：许可证与第三方资产。

**rclone**

- `fs/rc/jobs/job.go`：`Job`、`Jobs`、`NewJob`、`getAsync`、`getGroup`、`rcJobStatus`、`rcJobList`、`rcJobStop`、过期。
- `fs/rc/rcserver/rcserver.go`：`Prefer: respond-async`、`x-rclone-jobid`、202。
- `fs/accounting/stats.go`：`StatsInfo`、`RemoteStats`、`calculateTransferStats`、`eta`、`averageLoop`。
- `fs/accounting/stats_groups.go`：`core/stats`、`core/transferred`、`core/group-list`、`WithStatsGroup`。
- `fs/accounting/accounting.go`、`transfer.go`、`transfermap.go`：`Account`、`Transfer`、`TransferSnapshot`、`averagePeriod = 16`。
- `fs/rc/rc.go`：`JobExpireDuration` / `JobExpireInterval` 默认值。
- `fs/config.go`：`--partial-suffix`。
- 官方文档：`docs/content/rc.md`（异步 job、job/status、stats group、core/stats、core/transferred）。

**RDH 当前工作树（用于第 6 节对齐）**

- `src/researchdatahub/progress/events.py`、`recorder.py`、`journal.py`。
- `src/researchdatahub/api/ws.py`、`api/runner.py`、`api/context.py`。
- `src/researchdatahub/scheduler/worker.py`、`scheduler/source_isolation.py`。
- `src/researchdatahub/manifest/schema.py`、`studio/store.py`、`transfer/base.py`。

### 7.3 结论的证据状态

| 结论 | 状态 | 依据 |
|---|---|---|
| aria2 内部只有 `WAITING`/`ACTIVE`，暂停是标志 | **VERIFIED** | `src/RequestGroup.h:80-86`、`:182`；`src/RequestGroup.cc:1020` |
| aria2 对外状态在 `tellStatus` 派生 | **VERIFIED** | `src/RpcMethodImpl.cc:1019-1029`、`:833-841` |
| aria2 WebSocket 通知只带 gid，HTTP 不支持通知 | **VERIFIED** | `src/WebSocketSessionMan.cc:68-125`；官方文档 `aria2c.rst:2325-2329` |
| aria2 速度是 10 秒滑动窗口 | **VERIFIED** | `src/SpeedCalc.cc:45`、`:70-84` |
| aria2 控制文件 `.aria2` + `--save-session` 双层持久化 | **VERIFIED** | `src/SaveSessionCommand.cc`、`src/OptionHandlerFactory.cc:122`；官方文档 `aria2c.rst:2078-2094`、`:1651-1665` |
| Motrix 用 500 ms/10 s 自适应轮询 + 16 ms 快照合并 | **VERIFIED** | `polling-scheduler.ts:9-10`、`task-update-publisher.ts:19-27` |
| Motrix SQLite sidecar + aria2 生命周期事实源 | **VERIFIED** | `session-manager.ts:847-860`、`motrix-database.ts`、`migrations/v1.ts` |
| Motrix 源码 MIT，但捆绑 aria2 GPL、部分资产 NOASSERTION | **VERIFIED** | `LICENSE`、`package.json:14`、`THIRD_PARTY_NOTICES.md:100-112` |
| rclone `_async` 用 `context.Background()` 切断请求生命周期 | **VERIFIED** | `fs/rc/jobs/job.go:229-245`、`:293-310` |
| rclone Job 无状态枚举，只有 Finished/Success | **VERIFIED** | `fs/rc/jobs/job.go:33-56` |
| rclone 速度是 1 s 采样 + 16 周期 EWMA | **VERIFIED** | `fs/accounting/stats.go:345-375`、`accounting.go:101` |
| rclone `job/status` 文档有 `progress`，源码未实现 | **STATIC_MISMATCH（已核对）** | 文档 `rc.md:1517` vs `job.go:33-56`、`:374-390` |
| rclone `core/transferred` 文档有 `jobid`，源码未实现 | **STATIC_MISMATCH（已核对）** | 文档 `rc.md:1300` vs `transfer.go:13-30`、`stats.go:537-550` |
| RDH 当前 ws.py 是事件驱动 + 快照 + 回放 | **VERIFIED（工作树静态）** | `src/researchdatahub/api/ws.py` 当前内容 |
| RDH `ProgressRecorder` 的 EWMA 按回调次数而非时间 | **VERIFIED（静态）** | `progress/recorder.py:160-190` |
| RDH 续传前缀会进入首次 speed/avg 计算 | **VERIFIED（静态推导）** | `transfer/base.py:1121`、`:1203`、`:1325`；`progress/recorder.py:40-60` |
| RDH `api/ws.py` 的 snapshot/replay watermark 可能冲突 | **VERIFIED（静态推导）** | `api/ws.py:129-170`、`progress/events.py:203-210` |

### 7.4 未验证 / 未运行

- **NOT_RUN**：没有编译或运行 aria2、Motrix、rclone；没有执行它们的测试套件；没有做真实下载、断网、限速、并发压测。
- **NOT_RUN**：没有对 RDH 当前工作树运行测试；第 6 节的“剩余风险”来自静态阅读，不是运行时复现。
- **UNVERIFIED**：Motrix 打包后的实际行为（aria2 版本、WS 重连、SQLite 迁移）未在本机启动验证；结论绑定源码静态阅读。
- **UNVERIFIED**：aria2 在高并发/慢客户端下的通知时序、WebSocket 背压、事件丢失率未实测。
- **UNVERIFIED**：rclone stats group 在大量并发 job 下的内存/锁竞争未实测；本文只引用源码与文档。
- **UNVERIFIED**：RDH 的 `progress_events` 在长时间运行下的表增长、WAL 压力、清理策略未实测。
- **范围限制**：没有通读三个项目的全部源码；只读了第 7.2 节列出的文件。aria2 的 BT/Metalink 细节、Motrix 的 renderer 组件、rclone 的各后端实现均未展开。
- **版权**：本文没有复制第三方代码；出现的类名、函数名、字段名仅用于定位与评论，来源已在路径中标注。




