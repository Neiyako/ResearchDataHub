# 卸载

## macOS / Linux

```bash
./scripts/uninstall.sh          # 预览
./scripts/uninstall.sh --yes    # 删除仓库内 .venv
```

## Windows

```powershell
.\scripts\uninstall.ps1         # 预览
.\scripts\uninstall.ps1 -Yes    # 删除 .venv
```

## 会删除什么

- 仓库内 `.venv`。

## 不会删除什么

- 状态根 `~/.rdh`（研究数据、Manifest、凭据、route 经验）。
- `~/.claude/skills`、`~/.codex/skills` 中由其它方式安装的内容。

## 移除 Agent 集成

```bash
claude mcp remove rdh-mcp
codex mcp remove rdh-mcp
./scripts/install_skills.sh --uninstall
```

OpenCode / DSH 请删除对应 MCP 配置条目。

## 彻底删除数据

确认不再需要后自行执行（**不可恢复**）：

```bash
rm -rf -- "$HOME/.rdh"
```

Windows：

```powershell
Remove-Item -Recurse -Force -Path "$env:USERPROFILE\.rdh"
```

删除前先备份，见 [备份与恢复](backup-and-restore.md)。

## 相关

- [更新](update.md)
- [存储](../configuration/storage.md)
