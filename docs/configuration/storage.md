# 存储布局

状态根由 `configs/defaults.yaml` 的 `defaults.storage.root` 决定，默认 `~/.rdh`。

```text
~/.rdh/
├── manifest.db      # SQLite：请求/计划/任务/事件/文件/完整性证据
├── raw/             # 通过校验的正式数据（默认只读）
├── staging/         # 下载中（.part 文件）
├── quarantine/      # 校验失败或不完整
├── temp/            # 进程临时文件
├── archive/         # 归档/打包产物
├── routes.json      # route 经验与 qualification
└── approval.key     # 审批令牌 HMAC 密钥
```

五个子目录必须互不相同；模型校验会拒绝重叠配置，避免隔离文件覆盖正式数据。

## 数据流转

```text
远端 → staging/<asset>.part → 校验 → raw/<asset>
                                  └→ quarantine/<asset>（失败）
```

- 正式文件默认不覆盖；目标已存在时报告冲突。
- 校验失败的文件不会被静默删除，便于排查。
- 断点续传只在远端 Range/ETag 能自证一致时启用。

## 外置盘

```bash
rdh init --root /Volumes/ResearchSSD/rdh
# 或修改 configs/defaults.yaml 的 storage.root
```

迁移已有状态根：

1. 停止所有 `rdh task run` / MCP Server；
2. 备份 `manifest.db`（见 [备份与恢复](../operations/backup-and-restore.md)）；
3. 整体复制目录；
4. 用新 `--root` 启动并运行 `rdh status`。

## 磁盘空间

`storage.free_space_floor_gb` 是落盘前的剩余空间下限（默认 20 GiB）。
低于阈值时停止下载并报错，而不是写坏半个文件。

## 相关

- [配置参考](../configuration.md)
- [完整性](../data-integrity.md)
- [恢复](../recovery.md)
