# 目录约定

RDH 的**运行状态**默认集中在 `~/.rdh`，不随平台迁移已有数据。
用户级配置/缓存/日志目录遵循各平台惯例，供诊断与未来集成使用。

| 用途 | Windows | macOS | Linux |
|---|---|---|---|
| 状态根（默认） | `%USERPROFILE%\.rdh` | `~/.rdh` | `~/.rdh` |
| 配置目录 | `%APPDATA%\RDH` | `~/Library/Application Support/RDH` | `$XDG_CONFIG_HOME/rdh` 或 `~/.config/rdh` |
| 数据目录 | `%LOCALAPPDATA%\RDH` | `~/Library/Application Support/RDH` | `$XDG_DATA_HOME/rdh` 或 `~/.local/share/rdh` |
| 缓存目录 | `%LOCALAPPDATA%\RDH\Cache` | `~/Library/Caches/RDH` | `$XDG_CACHE_HOME/rdh` 或 `~/.cache/rdh` |
| 日志目录 | `%LOCALAPPDATA%\RDH\Logs` | `~/Library/Logs/RDH` | `$XDG_STATE_HOME/rdh/logs` 或 `~/.local/state/rdh/logs` |

实际值可用以下命令查看（只读）：

```bash
rdh doctor
```

## 状态根为什么仍是 ~/.rdh

已有用户的 Manifest、下载记录与凭据都在 `~/.rdh`。为"平台惯例"自动迁移会破坏
现有安装，因此默认值保持不变。需要更换时：

```bash
rdh init --root /path/to/state
```

优先级：`--root` > 配置文件 `storage.root` > `~/.rdh`。
`RDH_HOME` 不是自动覆盖；只有配置写成 `env:RDH_HOME` 或 `${RDH_HOME}/...` 时才参与展开。

## 相关

- [存储](storage.md)
- [环境变量](environment.md)
- [备份与恢复](../operations/backup-and-restore.md)
