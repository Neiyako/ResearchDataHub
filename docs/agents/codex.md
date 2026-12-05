# Codex 接入

## 1. 安装 RDH

```bash
./scripts/install.sh
rdh init
rdh doctor
```

Windows：`.\scripts\install.ps1`。

## 2. 注册 MCP Server

```bash
codex mcp add rdh-mcp --env RDH_ROOT="$HOME/.rdh" -- rdh-mcp
codex mcp list
```

若 `rdh-mcp` 不在 `PATH` 上，把命令换成绝对路径：

```bash
codex mcp add rdh-mcp --env RDH_ROOT="$HOME/.rdh" -- /absolute/path/to/.venv/bin/rdh-mcp
```

手工写 `~/.codex/config.toml`（或 `$CODEX_HOME/config.toml`）：

```toml
[mcp_servers.rdh-mcp]
command = "rdh-mcp"
args = []
enabled = true

[mcp_servers.rdh-mcp.env]
RDH_ROOT = "/Users/you/.rdh"
```

`env` 表的值**必须是字符串**。Windows 路径写成 `"C:\\Users\\you\\.rdh"` 或使用正斜杠。

## 3. 安装 Skills

```bash
./scripts/install_skills.sh --dry-run
./scripts/install_skills.sh --codex-only
```

Windows：`.\scripts\install_skills.ps1 -CodexOnly`。

Codex 的 Skill 调用前缀与 Claude Code 不同，以 Codex 当前文档为准。

## 4. 重启并确认

重启 Codex 进程后确认 MCP 可见，然后按
[Agent 概览](overview.md#安全边界) 的两阶段流程执行任务。

## 5. 移除

```bash
codex mcp remove rdh-mcp
./scripts/install_skills.sh --uninstall
```

## 已知限制

- 本版本没有在真实 Codex 会话中做端到端验证。
- `~/.codex` 的其它设置不会被 RDH 修改；`rdh agent` 只打印片段。
