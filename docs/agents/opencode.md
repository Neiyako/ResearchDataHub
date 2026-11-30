# OpenCode 接入

OpenCode 使用 `opencode.json`（项目级）或用户级配置文件。RDH 只使用其**本地 MCP**配置，
不依赖任何 OpenCode 专属插件。

## 1. 安装 RDH

```bash
./scripts/install.sh
rdh init
rdh doctor
```

## 2. 写入 MCP 配置

项目根目录的 `opencode.json`：

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "rdh": {
      "type": "local",
      "command": ["rdh-mcp"],
      "enabled": true,
      "environment": {
        "RDH_ROOT": "/Users/you/.rdh"
      }
    }
  }
}
```

Windows 示例：

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "rdh": {
      "type": "local",
      "command": ["rdh-mcp"],
      "enabled": true,
      "environment": {
        "RDH_ROOT": "C:\\Users\\you\\.rdh"
      }
    }
  }
}
```

`rdh agent config --client opencode` 会按当前状态根打印同样的片段。

## 3. Skills

OpenCode 对 Agent Skills 的支持以其当前文档为准。RDH **不自动安装** OpenCode 的 Skill；
canonical `SKILL.md` 在仓库 [`skills/`](../../skills/)，可按 OpenCode 支持的方式引用。

## 4. 重启并确认

重启 OpenCode 后确认 `rdh` MCP 已加载。建议先调用只读工具：

```text
search_datasets(query="ERA5")
```

## 5. 移除

删除 `opencode.json` 中的 `mcp.rdh` 条目并重启。

## 已知限制

- 本版本没有在真实 OpenCode 会话中做端到端验证。
- 配置字段名以 OpenCode 当前文档为准；若格式变更，以 `rdh agent config` 输出为起点调整。
