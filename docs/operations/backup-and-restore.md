# 备份与恢复

## 备份什么

| 内容 | 路径 | 说明 |
|---|---|---|
| Manifest | `<root>/manifest.db` | 请求/计划/任务/事件/文件/完整性证据 |
| 正式数据 | `<root>/raw/` | 已交付的科研文件 |
| Route 经验 | `<root>/routes.json` | qualification 与历史测量 |
| 审批密钥 | `<root>/approval.key` | 丢失后已签发令牌失效，需重新生成计划 |

`staging/`、`temp/` 是临时区，通常无需备份；`quarantine/` 视排查需要保留。

## 备份 Manifest（运行中也安全）

SQLite 使用 WAL 模式。复制单个 `manifest.db` 可能漏掉 WAL 中的事务。推荐：

```bash
sqlite3 ~/.rdh/manifest.db ".backup '/backup/rdh-manifest-$(date +%F).db'"
```

或先停止任务，再整体复制状态根。

## 恢复

1. 停止所有 RDH 进程；
2. 把备份的 `manifest.db` 放回 `<root>/`；
3. 确保 `raw/` 与数据库记录一致；
4. 运行：

```bash
rdh doctor
rdh status
rdh task reconcile
```

## 只恢复数据、不要历史

新建状态根并 `rdh init --root <new-root>`，再把需要的 `raw/` 文件复制过去。
不要手工写 `manifest.db`。

## 相关

- [存储](../configuration/storage.md)
- [更新](update.md)
- [恢复流程](../recovery.md)
