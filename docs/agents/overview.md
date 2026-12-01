# Agent 接入概览

RDH 通过 **MCP over stdio** 向 AI Coding Agent 暴露 42 个工具。CLI 与 MCP 共用同一套
Core service，业务逻辑不在 handler 里。

## 工作区记忆（必用）

每个 Agent 在任务开始前调用 `recall_workspace_memory` 检索同类任务的失败与最优路径，
任务结束后调用 `remember_workspace_memory` 记录经验（失败写原因与规避方式，成功写最短
路径与验证证据）。记忆位于 `<storage.root>/agent/workspace-memory.jsonl`，按工作区隔离、
不含凭据；运行结束的自动复盘也会写入同一文件。

## 支持矩阵

| 客户端 | MCP 配置 | 官方注册方式 | Skills 自动安装 | 备注 |
|---|---|---|---|---|
| Claude Code | `~/.claude.json` 或项目 `.mcp.json` | `claude mcp add` | 是 | 已验证的命令格式 |
| Codex | `~/.codex/config.toml` 或 `$CODEX_HOME/config.toml` | `codex mcp add` | 是 | `env` 值必须是字符串 |
| OpenCode | `opencode.json` 或 `~/.config/opencode/opencode.json` | 手工写 `mcp` 段 | 否 | 以 OpenCode 当前文档为准 |
| DSH | 以 DSH 当前文档为准 | 手工配置 | 否 | 只保证 stdio 传输 |
| 其它 MCP 客户端 | 任意 | 手工配置 | 否 | 见 [通用 MCP](#通用-mcp) |

**本版本没有在真实 Claude Code / Codex / OpenCode / DSH 会话中做端到端验证。**
上面的命令与格式来自各客户端公开文档；本版没有做客户端端到端验证。

## 前置条件

```bash
python -m pip install -e ".[mcp]"
rdh init
rdh doctor
```

`rdh-mcp` 必须在客户端能找到的 `PATH` 上；使用虚拟环境时建议在配置里写绝对路径。

## 查看与生成配置

```bash
rdh agent bootstrap                 # 首次接入：身份、版本、工具、Skills、环境
rdh agent manifest                  # 完整 Agent Manifest
rdh agent instructions              # 权威操作说明
rdh agent skills                    # 列出 canonical Skills
rdh agent health                    # 集成就绪度
```

MCP 注册命令与配置片段见各客户端页面。

## Skills

canonical 源在仓库 [`skills/`](../../skills/)：

- `data-discovery`
- `environment-setup`
- `data-acquisition`
- `data-validation`

安装：

```bash
./scripts/install_skills.sh --dry-run
./scripts/install_skills.sh
```

Windows：`.\scripts\install_skills.ps1 -DryRun`。

## 安全边界

- RDH 不索取、不打印、不上传密码 / token / API Key。
- 写操作分两阶段：`create_execution_plan` 签发一次性审批令牌，用户确认后
  `submit_acquisition` 才执行。
- 所有工具返回统一信封 `{ok, data, error, meta}`；失败也是结构化响应。

## 通用 MCP

任意支持 stdio MCP 的客户端，按以下参数配置：

```text
transport: stdio
command:   rdh-mcp
args:      []
env:       RDH_ROOT=<状态根，默认 ~/.rdh>
```

若客户端支持 `cwd`，建议设为仓库根目录，以便找到 `configs/defaults.yaml`；
也可以显式传 `--config` / `--sources`。
