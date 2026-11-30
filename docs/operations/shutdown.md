# 关闭与中断

## 正常中断

在 `rdh task run` 的终端按 `Ctrl-C`。已完成任务保持终态，运行中任务按租约与心跳
在超时后由恢复流程接管。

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

由客户端关闭连接即可；RDH 不持有后台下载线程（下载发生在 `submit_acquisition` 的
同步执行或 `rdh task run` 中）。

## 不要

- 不要直接删除 `manifest.db` 或 `staging/` 来"停止"任务。
- 不要用 `kill -9` 作为常规手段；优先 `Ctrl-C`。
- 不要在任务运行时移动状态根。

## 相关

- [恢复](../recovery.md)
- [任务运行时](../architecture/task-runtime.md)
- [备份与恢复](backup-and-restore.md)
