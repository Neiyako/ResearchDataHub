# 更新

## 从源码更新

```bash
git pull
.venv/bin/python -m pip install -e ".[mcp,sci]"
.venv/bin/rdh db migrate
.venv/bin/rdh doctor
```

Windows：

```powershell
git pull
.\.venv\Scripts\python.exe -m pip install -e ".[mcp,sci]"
.\.venv\Scripts\rdh.exe db migrate
.\.venv\Scripts\rdh.exe doctor
```

## 更新前

1. 停止运行中的 `rdh task run` 与 MCP Server；
2. 备份 `manifest.db`（见 [备份与恢复](backup-and-restore.md)）；
3. 记录当前版本：`rdh version`。

## 迁移

`rdh db migrate` 幂等，只应用未执行的迁移。迁移失败会整体回滚。
不要手工改 schema 版本或删表。

## 依赖变化

- 新增可选依赖时，`pyproject.toml` 的 extras 会变化；按发布说明重装。
- Python 版本下限可能随版本提高；`rdh doctor` 会报告。

## 回滚

```bash
git checkout <previous-tag>
.venv/bin/python -m pip install -e ".[mcp,sci]"
```

数据库迁移通常向前兼容；若新版本已升级 schema，回滚前请先确认旧版本能读取该 schema，
否则从备份恢复。

## 相关

- [启动](startup.md)
- [卸载](uninstall.md)
- [变更日志](../../CHANGELOG.md)
