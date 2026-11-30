# ResearchDataHub

**Agent-native 科研数据获取与同步基础设施。**

RDH 把"找到数据源 → 检查本机条件 → 规划任务 → 断点续传 → 完整性校验 → 交付并留痕"
做成一条可重复的流程。它面向气象、气候、遥感与地球科学数据，既可以在终端里用 `rdh`
逐步执行，也可以通过 MCP 交给 Claude Code、Codex 等 AI 助手操作。

RDH 不替你做分析、建模或绘图。它负责把数据可靠地取回来，并留下足够的证据说明：
数据来自哪里、是否完整、什么时候取得、哪些步骤没有验证。

---

## 为什么需要 RDH

直接下载科研数据时，常见问题包括：

- 同一份数据散落在多个平台，名称、变量名和区域写法各不相同。
- 大文件下载中断后只能从头开始，或留下无法判断完整性的半个文件。
- 文件"存在"不等于"内容正确"，但很多流程把两者混为一谈。
- 一次数据获取过后，无法追溯来源、请求参数和校验结果。
- AI 助手在长任务中丢失上下文，或把未验证的结果说成已完成。

RDH 把这些步骤固定下来：任务状态存 SQLite，下载可恢复，校验失败的文件进入隔离区，
交付清单记录来源与证据。**未验证就是未验证，不会标记为通过。**

## 核心能力

| 能力 | 做什么 | 入口 |
|---|---|---|
| 数据集发现 | 搜索、检视、比较配置中已声明的数据集与 Provider 能力 | `search_datasets` / `inspect_dataset` / `compare_datasets` |
| 环境检查 | 检查依赖、凭据**名称**、端点可达性与磁盘空间 | `check_environment` / `validate_environment` |
| 路线选择 | 候选 route 探测、能力矩阵、qualification 与可解释选择 | `rdh route` / `get_route_status` |
| 需求校验与估算 | 规范化请求，估算任务数与字节规模 | `validate_request` / `estimate_acquisition` |
| 计划与审批 | 拆分任务、落库计划、签发一次性审批令牌 | `create_execution_plan` / `submit_acquisition` |
| 持久任务运行时 | SQLite 状态机、租约/心跳、重试退避、崩溃恢复与对账 | `rdh task` |
| 传输 | HTTP / S3 / CDS API；断点续传、`.part` 临时文件、原子提交 | `rdh task run` |
| 完整性校验 | 大小、校验和、格式、NetCDF 可打开性、变量/时间/元数据 | `rdh file verify` / `verify_dataset` |
| 交付与留痕 | 交付清单、报告、文件登记与事件历史 | `rdh report generate` / `get_manifest` |
| Agent 接入 | MCP over stdio，18 个工具；4 个官方 Skill | `rdh-mcp` / `skills/` |

## 架构

```text
AI Agents（Claude Code / Codex / MCP 客户端）
        |
        |  MCP over stdio（18 工具，统一信封）
        v
+----------------------+        +---------------------------+
|  MCP Server (rdh-mcp)|        |  CLI (rdh)                |
+----------+-----------+        +-------------+-------------+
           |                                  |
           +----------------+-----------------+
                            v
              catalog / environment / routing / planner
                            |
                            v
         scheduler（租约、心跳、恢复、对账）
                            |
                            v
      transfer（HTTP / S3 / CDS API，可续传）
                            |
                            v
      storage（staging → raw / quarantine，原子提交）
                            |
                            v
      integrity（校验链） → manifest（SQLite）→ reporting（清单/报告）
```

平台差异集中在 `researchdatahub.platform` 与各传输/存储适配器中；科学业务逻辑不分平台分支。

## 平台支持

| 平台 | 状态 | 说明 |
|---|---|---|
| Linux | 已实现 | 主要开发与运行环境 |
| macOS（Apple Silicon / Intel） | 已实现 | Python 3.12+；依赖支持情况由依赖本身决定 |
| Windows 10/11 | 已实现 | PowerShell 安装脚本；路径由 `pathlib` 处理 |

**本版本没有执行跨平台测试或安装验证。** 上表表示"代码按跨平台方式实现并有对应脚本"，
不代表已在每个平台实机验证。详见 [平台支持](docs/platform-support.md) 与 [已知限制](#已知限制)。

## 安装

需要 **Python 3.12 或更高版本**。安装只改动仓库内 `.venv` 与 RDH 状态根，不需要管理员权限。

### macOS / Linux

```bash
git clone https://github.com/Neiyako/ResearchDataHub.git
cd ResearchDataHub
./scripts/install.sh
```

### Windows（PowerShell）

```powershell
git clone https://github.com/Neiyako/ResearchDataHub.git
cd ResearchDataHub
.\scripts\install.ps1
```

两个脚本都支持 `--dry-run` / `-DryRun` 预览，并可用 `--root` / `-Root` 指定状态根。
手动安装：

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[mcp,sci]"
rdh init
rdh doctor
```

Windows 手动安装把激活命令换成 `.\.venv\Scripts\Activate.ps1`。
详细步骤：[Windows](docs/installation/windows.md) · [macOS](docs/installation/macos.md) · [Linux](docs/installation/linux.md)。

## 快速开始

```bash
rdh init                 # 创建 ~/.rdh、Manifest 数据库与存储目录（幂等）
rdh doctor               # 只读体检：Python、平台、配置、存储、Manifest、依赖、凭据
rdh version              # 工具版本 / 数据契约版本 / 运行时
rdh source list          # 查看配置中的数据源
```

复制数据源模板并按需填写（不要把密钥写进仓库）：

```bash
cp configs/sources.example.yaml configs/sources.yaml
rdh config validate
```

一次采集的典型链路：

```bash
rdh request validate examples/era5-request.yaml
rdh route plan examples/era5-request.yaml
rdh route evaluate examples/era5-request.yaml --no-probe
rdh route select examples/era5-request.yaml
rdh plan create examples/era5-request.yaml
rdh task run <plan_id>
rdh report generate <request_id>
```

首次使用建议先用小范围、短时间的数据确认配置，再扩大到正式任务。

## Agent 接入

RDH 的 MCP Server 使用 **stdio**，工具返回统一信封 `{ok, data, error, meta}`。
写操作分两阶段：`create_execution_plan` 签发一次性审批令牌，用户确认后
`submit_acquisition` 才执行。

查看本机检测到的客户端与配置路径：

```bash
rdh agent list
rdh agent config --client claude      # 也可用 codex / opencode / dsh
rdh agent config --client claude --json
```

`rdh agent config` 只**打印**配置片段与注册命令，不修改你已有的客户端配置。
命令示例：

```bash
# Claude Code
claude mcp add --transport stdio --env RDH_ROOT="$HOME/.rdh" rdh-mcp -- rdh-mcp

# Codex
codex mcp add rdh-mcp --env RDH_ROOT="$HOME/.rdh" -- rdh-mcp
```

安装官方 Skills（4 个，canonical 源在 [`skills/`](skills/)）：

```bash
./scripts/install_skills.sh --dry-run
./scripts/install_skills.sh
```

Windows 使用 `.\scripts\install_skills.ps1`。各客户端差异与限制见
[Agent 概览](docs/agents/overview.md)，逐客户端指南：
[Claude Code](docs/agents/claude-code.md) · [Codex](docs/agents/codex.md) ·
[OpenCode](docs/agents/opencode.md) · [DSH](docs/agents/dsh.md) · [排障](docs/agents/troubleshooting.md)。

## Agent 使用流程

Agent 连接后按 Skill 描述调用工具，典型顺序：

```text
search_datasets → inspect_dataset → compare_datasets
→ get_provider_capabilities → check_environment → validate_environment
→ validate_request → estimate_acquisition → create_execution_plan
→（用户确认 approval_token）→ submit_acquisition
→ get_task_status → verify_dataset → get_manifest
```

你可以直接说：

> 获取 2024 年 1 月中国区域的 ERA5 小时 2 米气温与风场，先检查数据源和我的配置，
> 给出计划，不要立即下载。

RDH 会返回数据源、任务规模、缺失配置和需要确认的事项。

## 数据源

| 来源 | 能力 | 条件 |
|---|---|---|
| Copernicus CDS | ERA5 等数据集的查询、规划与下载 | 通常需要 CDS 个人访问令牌 |
| NSF NCAR GDEX / RDA | 目录查询、文件发现与下载 | 公开资源可直接使用，受平台规则约束 |
| NASA Earthdata | CMR 目录查询与能力声明 | 受保护资源下载需要 Earthdata 账号 |
| Copernicus Data Space | STAC/OData 目录查询与 OAuth2 配置 | 真实下载需要 CDSE 账号 |

Google Earth Engine、FTP、SFTP、Globus、Zarr 等当前**未实现**为受支持来源。
RDH 会明确报告未实现或未验证，不把预留接口说成可用功能。

## 数据、Manifest 与 DBAS

- 下载中的文件只存在 `staging/`，使用 `.part` 临时文件。
- 校验通过后才原子提交到 `raw/`；失败文件进入 `quarantine/` 并保留原因。
- SQLite `manifest.db` 记录请求、计划、任务、事件、文件与完整性证据，是运行状态的事实来源。
- `report generate` 生成人类可读报告与交付清单，记录来源、大小、校验和与取得时间。
- 交付清单可用于后续 DBAS 或其它数据管理流程；RDH 不替代 DBAS 本身。

## 配置与存储

默认状态根为 `~/.rdh`（可用 `--root` 或配置里的 `storage.root` 覆盖）。其下包括：

```text
~/.rdh/
├── manifest.db      # SQLite：请求/计划/任务/事件/文件登记
├── raw/             # 通过校验的正式数据（默认只读）
├── staging/         # 下载中
├── quarantine/      # 校验失败
├── temp/            # 进程临时文件
├── archive/         # 归档产物
├── routes.json      # route 经验与 qualification
└── approval.key     # 审批令牌 HMAC 密钥（本地）
```

配置参考：[配置说明](docs/configuration.md) · [目录约定](docs/configuration/directories.md) ·
[存储](docs/configuration/storage.md) · [凭据](docs/configuration/credentials.md) ·
[环境变量](docs/configuration/environment.md)。

## 更新与卸载

```bash
# 更新：拉取新版本后重装依赖并应用迁移
git pull
.venv/bin/python -m pip install -e ".[mcp,sci]"
.venv/bin/rdh db migrate

# 卸载：只删除 .venv，保留 ~/.rdh
./scripts/uninstall.sh          # 预览
./scripts/uninstall.sh --yes
```

Windows 使用 `.\scripts\uninstall.ps1`。卸载脚本**不会**删除研究数据。
详见 [更新](docs/operations/update.md) · [卸载](docs/operations/uninstall.md) ·
[备份与恢复](docs/operations/backup-and-restore.md)。

## 安全

- 凭据只通过环境变量或受控配置引用提供，不写入仓库、日志或报告。
- 预签名 URL 中的令牌与签名在日志中脱敏。
- MCP 写操作需要一次性审批令牌；令牌不落文件、不回显全文。
- 本地服务默认只通过 stdio 与客户端通信，不监听公网端口。
- 错误信息不包含堆栈、密钥或完整路径。

## 已知限制

- **没有图形界面，也没有 REST/HTTP API。** 本版本的产品入口是 CLI 与 MCP over stdio。
- **没有 `agent_bootstrap` MCP 工具。** Agent 通过 Skills 与 18 个工具完成引导。
- 本版本**未运行测试、未做安装验证、未做跨平台实机验证**。
- CDS 真实取数链路的最后一次实测是 2026-11-04，本版本未重新验证。
- NASA Earthdata 与 Copernicus Data Space 的真实受保护资源下载**未验证**。
- Google Earth Engine 未实现。
- OpenCode 与 DSH 的配置格式以各自当前文档为准；本仓库只提供 stdio 连接方式。
- 真实公网远程 Worker 节点未验证；本机环回的远程协议有实现。

完整边界见 [平台支持](docs/platform-support.md) 与各 Provider 文档。

## 项目边界

RDH 负责数据发现、获取、恢复、校验、记录与交付。以下工作不在范围内：

- 数据清洗、特征工程、统计分析与建模。
- 绘图与论文写作。
- 替用户申请账号或绕过访问限制。
- 把未验证的文件标记为正式结果。

## 参与贡献

- 提交前请保持 `ruff` / `mypy` 与现有测试风格一致。
- 不提交真实密钥、研究数据、数据库文件或本机绝对路径。
- 新增数据源时，先读 [模块边界](docs/module-boundaries.md) 与 [决策记录](docs/decisions/)。
- 问题与建议：<https://github.com/Neiyako/ResearchDataHub/issues>

## 许可证

MIT，详见 [LICENSE](LICENSE)。引用信息见 [CITATION.cff](CITATION.cff)。

## 进一步阅读

- [架构](docs/architecture.md) · [MCP 接口](docs/mcp.md) · [Agent 协议](docs/architecture/agent-protocol.md)
- [任务运行时](docs/architecture/task-runtime.md) · [数据契约](docs/data-contract.md)
- [数据完整性](docs/data-integrity.md) · [恢复](docs/recovery.md) · [运维](docs/operations.md)
- [Skills](docs/skills.md) · [变更日志](CHANGELOG.md) · [参与贡献](CONTRIBUTING.md)
