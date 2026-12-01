# 关闭与中断

## 正常中断

在 `rdh task run` 的终端按 `Ctrl-C`（或向进程发送 `SIGTERM`）。已完成任务保持终态；
本进程持有的在途任务会**立即**回到 `RETRY_WAIT`（预算耗尽则 `FAILED`），不必等待租约过期。
重新运行同一计划即可继续。若进程是被 `kill -9` 杀死，下一次运行会根据 owner 中的
主机名+PID 识别失联进程并立即回收；也可手动执行：

```bash
rdh task recover
```

## 进程崩溃 / 断电

任务状态在 SQLite，不依赖进程内存。重新执行同一计划：

```bash
rdh task run <plan_id>
```

已完成任务不会重复下载；未完成任务根据远端文件身份决定续传或重下。

## 对账

```bash
rdh task reconcile
```

回收过期租约、标记崩溃遗留的 `RUNNING` 任务，并输出处理结果。

## 停止 MCP Server

由客户端关闭连接即可。`submit_acquisition` 会把执行交给**独立的 `rdh-api` 进程**，
MCP 断开不会中断下载；需要停止时请停止对应 `rdh-api` 进程，并在下次启动时由恢复流程
接管遗留的在途任务。

## 不要

- 不要直接删除 `manifest.db` 或 `staging/` 来"停止"任务。
- 不要用 `kill -9` 作为常规手段；优先 `Ctrl-C`。
- 不要在任务运行时移动状态根。

## 相关

- [恢复](../recovery.md)
- [任务运行时](../architecture/task-runtime.md)
- [备份与恢复](backup-and-restore.md)
