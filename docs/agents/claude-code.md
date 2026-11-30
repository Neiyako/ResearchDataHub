# Claude Code 接入

## 1. 安装 RDH

```bash
./scripts/install.sh
rdh init
rdh doctor
```

## 2. 注册 MCP Server

```bash
claude mcp add --transport stdio --env RDH_ROOT="$HOME/.rdh" rdh-mcp -- rdh-mcp
claude mcp list
```

若 `rdh-mcp` 不在 `PATH` 上：

```bash
claude mcp add --transport stdio --env RDH_ROOT="$HOME/.rdh" \
  rdh-mcp -- /absolute/path/to/.venv/bin/rdh-mcp
```

项目级配置也可写入 `.mcp.json`：

```json
{
  "mcpServers": {
    "rdh-mcp": {
      "command": "rdh-mcp",
      "args": [],
      "env": { "RDH_ROOT": "/Users/you/.rdh" }
    }
  }
}
```

## 3. 安装 Skills

```bash
./scripts/install_skills.sh --dry-run
./scripts/install_skills.sh --claude-only
```

Windows：`.\scripts\install_skills.ps1 -ClaudeOnly`。

## 4. 重启并确认

重启 Claude Code 或开启新会话，确认 MCP 显示已连接。可用只读工具试连：

```text
search_datasets(query="ERA5")
```

## 5. 执行一次任务

```text
validate_request(...) → estimate_acquisition(...)
→ create_execution_plan(...)  # 返回 approval_token
→ 用户确认
→ submit_acquisition(plan_id=..., approval_token=...)
→ get_task_status(task_ids=[...])
→ verify_dataset(...) → get_manifest(...)
```

## 6. 移除

```bash
claude mcp remove rdh-mcp
./scripts/install_skills.sh --uninstall
```

## 已知限制

- Skills 使用标准的 `name` + `description` + `metadata` frontmatter；不要添加
  Claude Code 专属字段，否则会破坏与其它客户端的兼容。
- 本版本没有在真实 Claude Code 会话中做端到端验证。
