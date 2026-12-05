# 启动

RDH 没有常驻守护进程。两种运行形态：

## CLI

```bash
rdh init
rdh doctor
rdh source list
rdh task run <plan_id>
```

`rdh task run` 在前台运行调度与传输线程，直到计划完成或你按 `Ctrl-C`。

## MCP Server

```bash
rdh-mcp --root ~/.rdh --log-level INFO
```

由 MCP 客户端（Claude Code / Codex 等）以 stdio 子进程启动，不需要单独开终端。
stdout 只输出协议帧，日志走 stderr。

## 启动顺序

1. `rdh init` 创建状态根与 Manifest；
2. `rdh doctor` 只读体检；
3. 配置数据源（`configs/sources.yaml`）并 `rdh config validate`；
4. 生成计划；
5. 执行任务或交给 Agent。

## 不要重复启动

同一状态根可以同时有多个 `rdh task run` 进程吗？不建议。任务领取使用租约与心跳，
重复启动会增加竞争与重复日志；需要并行时用单个进程的 `--max-workers` 控制并发。

## 相关

- [关闭](shutdown.md)
- [更新](update.md)
- [配置](../configuration.md)
