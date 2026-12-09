# ResearchDataHub（RDH）

[English](README.md) · **简体中文**

[![CI](https://github.com/Neiyako/ResearchDataHub/actions/workflows/ci.yml/badge.svg)](https://github.com/Neiyako/ResearchDataHub/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-0f6b5c.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-0f6b5c.svg)](pyproject.toml)

**官网：** [neiyako.github.io/ResearchDataHub](https://neiyako.github.io/ResearchDataHub/) ·
**文档：** [文档中心](https://neiyako.github.io/ResearchDataHub/docs/) ·
**ERA5：** [用 Python 下载 ERA5](https://neiyako.github.io/ResearchDataHub/docs/era5-download/) ·
**GEE：** [导出 Google Earth Engine 数据](https://neiyako.github.io/ResearchDataHub/docs/gee-export/) ·
**FAQ：** [常见问题](https://neiyako.github.io/ResearchDataHub/docs/faq/)

**AI plans. RDH executes. Human controls.**

RDH 是一个开源的科研数据获取工具。你把需求说清楚，它负责找到合适的数据源、把大任务拆成可恢复的小任务、下载、校验，最后交给你一份能复查的清单。

它面向气候、气象、遥感和地球科学，目前接入了 Copernicus CDS（ERA5）、NSF NCAR GDEX/RDA、NASA Earthdata、Copernicus Data Space 和 Google Earth Engine。如果你经常要批量下载 ERA5、NCAR 这类数据，或者想让 AI 代跑流程但仍保留人工确认，RDH 就是为这种场景写的。

你可以把它当成三样东西来用：

- **本地 Web 应用**：在浏览器里审计划、看实时进度、管下载队列。
- **MCP Server**：让 Claude Code、Codex 这类 AI 助手直接调用。
- **命令行工具**：在终端里一步步执行，全程不用 AI。

RDH 只做数据获取这一段。它不替你做分析、画图或建模，也不会把「文件存在」当成「数据正确」。

## 快速开始

需要 Python 3.12+，以及 Node.js 20+（只用于构建前端）。

```bash
git clone https://github.com/Neiyako/ResearchDataHub.git
cd ResearchDataHub

python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1

python -m pip install -e ".[api,mcp,sci,cds]"
cd frontend && npm install && npx vite build && cd ..

rdh app init
rdh app open
```

`rdh app open` 会启动本地 `rdh-api`，并打开 http://127.0.0.1:8765/downloads 。

`rdh app init` 会建好数据库和存储目录，同时生成一把 Local API Key，放在 `<storage.root>/local_api_key`（权限 0600）。浏览器同源访问不需要它；外部程序调 REST 时带 `X-RDH-Key: <key>`。这把 Key 和第三方 AI 厂商的 API Key 是两回事。

可选组件按需安装：

| extra | 用途 |
|---|---|
| `api` | 本地 Web 应用（FastAPI + WebSocket） |
| `mcp` | 接入 AI 助手 |
| `sci` | 读取 NetCDF 等科研文件的基本信息 |
| `cds` | Copernicus CDS / ERA5 |
| `gee` | Google Earth Engine Export |

如果只要 CLI 和 MCP，不打算用浏览器：

```bash
python -m pip install -e ".[mcp,sci,cds]"
```

## 三种用法

### 1. 在浏览器里用

`rdh app open` 之后，下载中心会显示实时进度、速度、ETA 和 worker 状态（WebSocket 推送，断线重连会回放）。任务支持暂停、恢复、取消、重试和优先级；关掉浏览器或重启应用都不会中断下载。下载期间后端会阻止系统空闲休眠（macOS `caffeinate`、Windows `SetThreadExecutionState`、Linux `systemd-inhibit` / `gnome-session-inhibit`），页面也会申请 Screen Wake Lock，并把两层防休眠状态显示出来。设 `RDH_KEEP_AWAKE=0` 可整体关闭。

在「AI 服务」里可以选 OpenAI、Anthropic、DeepSeek、智谱 GLM、Moonshot Kimi、阿里云百炼、SiliconFlow 或自定义厂商，粘贴 Key、点一次测试，模型列表由厂商实时返回。Key 只进系统钥匙串或 0600 本地文件，前端和日志拿不到明文。

AI 的职责是把需求变成计划：它先调用本机工具核实数据源、存储和任务状态，把每一步工具调用和待办显示出来，再给出结论或结构化计划。它只产出草稿，不执行下载。你审阅变量、时间、空间、路线、请求拆分和目录规划；确认时会再跑一次严格校验，生成不可变版本。之后 AI 退出，下载由后台完成。

不配置 AI 也能用。计划可以手工导入，校验和下载完全本地。

### 2. 让 AI 助手调用（MCP）

把 `.venv/bin/rdh-mcp` 注册为 MCP 服务（具体写法取决于你用的助手），然后直接说：

> 获取 2015—2024 年中国区域的 ERA5 小时温度和风场，保存到当前项目的 `data/raw`。先检查数据源和我的配置，不要立即下载。

MCP 里 `submit_acquisition` 是唯一需要人工批准的写操作。Agent 派发后会确保 `rdh-api` 在运行、在浏览器打开下载中心，然后结束本轮；下载在后台继续。对应的 CLI 是：

```bash
rdh task submit <plan_id> --open-ui
rdh task submit <plan_id> --no-open-ui --json   # 无桌面环境：只派发，不打开浏览器
```

命令只在 API 健康检查通过、后台作业被接受后返回，并给出 `job_id` / `worker_id` / `app_url`。关闭终端不会中断下载；`RDH_OPEN_UI=0` 也可以关掉自动打开。

### 3. 在终端里用

```bash
cp configs/sources.example.yaml configs/sources.yaml

rdh config validate
rdh request validate examples/era5-request.yaml
rdh route plan examples/era5-request.yaml
rdh route evaluate examples/era5-request.yaml --no-probe
rdh route select examples/era5-request.yaml
rdh plan create examples/era5-request.yaml
rdh task run <plan_id> --max-tasks 1 --max-workers 1
rdh report generate <request_id>
```

第一次建议用小范围、短时间的数据把配置跑通，再扩大。

## 一次任务是怎么走完的

假设你说的是：

> 获取 2015—2024 年中国区域的 ERA5 小时温度和风场，保存到当前项目的 `data/raw`。

RDH 会走完六步：

1. **说清需求。** 数据集、变量、时间、区域、分辨率、格式、保存位置。日期边界、坐标顺序、变量名和单位都会被检查；各平台的内部命名交给适配器，不用背缩写。
2. **找数据源。** 先看官方入口，再看经过验证的其他入口。CDS 可以当回退路径，但不会因为习惯就自动优先。比较的是同一数据集和版本、变量/时间/区域覆盖、格式和分辨率、当前连通性、历史成功率和实测速度。速度不能抵消数据不一致或来源不明，每次选择都会记录原因。
3. **查本机环境。** 网络、代理、磁盘、依赖和凭据引用。缺账号就告诉你缺什么、怎么重查，不会伪造「已连接」或「已下载」。
4. **拆计划。** 一次需求往往对应很多文件。按日期、变量或数据源允许的自然范围拆分，每个任务单独记录状态；独立任务可以并行，并发数受本机资源和平台限制，避免压垮电脑或触发限流。
5. **下载与恢复。** 用临时文件，半个文件不会被当成正式结果；支持分段下载的文件记录字节范围；检查远端文件是否在下载过程中变化；超时、临时网络错误和平台限流做有限重试；进程退出、断电或断网后，能安全恢复的继续，恢复不了的标记失败或隔离。
6. **验证与交付。** 检查文件是否存在、是否为空、大小、校验和、格式是否可读；支持的科研格式再查变量、维度和时间。只有通过检查的文件才进正式目录；失败项进隔离区，失败原因保留。

路线策略默认 `bulk-first`（优先批量传输，CDS 不是默认入口），也可以选 `official-first`、`best-qualified`、`user-pinned` 或 `cds-restricted`。未实现或未验证的路线会原样标注，不会伪装成「数据不存在」。

## 支持的数据源

| 数据源 | 能做什么 | 需要什么 |
|---|---|---|
| Copernicus CDS | 查询、规划和下载 ERA5 等 CDS 数据集 | 通常需要 CDS 个人访问令牌 |
| NSF NCAR GDEX / RDA | 目录查询、文件发现和下载 | 公开资源可直接用，受平台规则约束 |
| NASA Earthdata | CMR 目录查询和能力声明 | 下载受保护资源需要 Earthdata 账号 |
| Copernicus Data Space | STAC / OData 目录查询和 OAuth2 配置 | 真实下载需要 CDSE 账号 |
| Google Earth Engine | 把数据集请求翻译成 Export 任务，返回 Drive 或 Cloud Storage 产物 | Google Cloud 项目 + Service Account 或 authorized-user JSON |

FTP、SFTP、Globus、Zarr 和其他没列出的平台目前不算已支持来源。RDH 会明确说「未实现」或「未验证」，不会把预留接口说成可用功能。

## 任务结束后你会看到什么

一次成功的获取通常留下：

- 通过校验的数据文件，默认交付到你指定的目录，例如 `data/raw`。
- `Delivery Manifest`：数据集、文件、大小、校验和、来源、取得时间。
- 下载任务和重试记录。
- 完整性检查报告。
- 失败项、缺失项和需要人工处理的事项。

默认不覆盖已有正式文件。目标位置有同名文件时，先报告冲突，由你决定怎么处理。

存储目录由 `configs/defaults.yaml` 里的 `storage.root` 决定，常见结构：

```
raw/          通过验证的原始数据
staging/      正在下载的临时文件
quarantine/   验证失败或不完整的文件
reports/      报告和交付清单
manifest.db   任务与文件登记数据库
```

建议把 `raw`、`staging` 和数据库放在空间足够的本地磁盘或外置 SSD；跨磁盘交付可能需要额外临时空间。

## 安全与可追溯

- 凭据只从环境变量或受控配置读取，不写进普通日志。
- 预签名 URL 里的令牌和签名会在日志中隐藏。
- 下载中的文件放在临时区域，验证通过后才原子提交。
- 原始数据默认保留为只读文件。
- 损坏或不完整的文件进隔离区，不会被静默删除。
- SQLite 保存任务状态、事件和文件登记，是运行过程的记录来源。

## 工作区记忆

Agent 在每轮任务前后都要用工作区记忆：开始前用 `recall_workspace_memory` 查同类任务的失败和最优路径；结束后用 `remember_workspace_memory` 记一条经验——失败写错误现象、原因和规避方式，成功写达成结果的最短路径和验证证据。

记忆存在 `<storage.root>/agent/workspace-memory.jsonl`，按工作区隔离、追加写入、不含凭据。`rdh task run`、后台作业和 MCP 执行结束后还会自动写一条运行汇总，Agent 忘了复盘也留得下证据。记忆是历史主张，套用前要用当前工具结果复核。

## 常用命令

```bash
rdh version                         # 版本、数据契约版本与运行环境
rdh init                            # 初始化数据库与存储目录
rdh doctor                          # 只读体检：环境、配置、依赖、凭据
rdh app init                        # 初始化本地应用 + Local API Key
rdh app open                        # 启动服务并打开下载中心
rdh agent bootstrap                 # Agent 首次接入的紧凑初始化包
rdh config validate                 # 检查 defaults.yaml / sources.yaml
rdh source list                     # 查看数据源
rdh db status                       # 查看数据库状态
rdh request validate <request.yaml> # 检查需求文件
rdh route plan <request.yaml>       # 发现可用路线
rdh plan create <request.yaml>      # 创建下载计划
rdh plan show <plan_id>             # 查看计划
rdh task submit <plan_id>           # 入队并交给后台 rdh-api（派发即停）
rdh task run <plan_id>              # 前台执行（调试 / 无 UI 环境）
rdh task pause|resume|cancel|retry  # 经状态机校验的任务控制
rdh task recover                    # 回收失联 worker 的租约
rdh task reconcile                  # 回收过期任务并对账
rdh file verify <path>              # 检查文件
rdh report generate <request_id>    # 生成报告
```

命令遇到未实现的能力会返回失败，不会假装成功。

## 遇到问题

| 现象 | 通常是什么 | 怎么办 |
|---|---|---|
| `environment variable ... is not set` | 请求所需的平台账号还没配 | 按平台说明设置环境变量，再跑 `rdh config validate` |
| 任务停在 `RETRY_WAIT` | 超时、临时网络错误或平台限流 | 等退避时间结束，重新运行任务 |
| 任务 `FAILED` | 权限、文件不存在，或请求超出数据源能力 | 看任务详情和报告里的错误原因，改需求或配置后重新生成计划 |
| 任务 `QUARANTINED` | 文件下载到了，但没通过完整性检查 | 看隔离目录里的原因文件和报告，它不会被当成正式数据 |
| 程序中途退出 | 进程、断电或断网 | 重新执行同一计划；已完成的任务不会重复下载，未完成的按远端文件身份续传或重来 |

## 平台支持与限制

- CI 在 Linux、macOS、Windows 三个平台和 Python 3.12 / 3.13 上跑 lint、strict mypy、离线测试、覆盖率门槛、MCP 契约检查和前端构建。
- CI 不覆盖需要真实账号的受保护资源下载（CDS / Earthdata / CDSE）和 GEE Export。这部分需要你配好凭据自己验证一次。
- 发布包内含前端构建产物；从源码安装要先 `cd frontend && npm install && npx vite build`。
- 没配 AI Provider 也能用：计划可手工导入，校验和下载完全本地。

## RDH 不做什么

- 数据清洗和特征工程。
- 统计分析、建模和机器学习。
- 绘图和论文写作。
- 替你申请平台账号或绕过访问限制。
- 把未经验证的文件标记为正式结果。

取回来的数据可以交给 xarray、MATLAB、R、Python 或其他工具继续处理。

## 进一步阅读

- 安装：[Windows](docs/installation/windows.md) · [macOS](docs/installation/macos.md) · [Linux](docs/installation/linux.md)
- [Agent 部署](docs/AGENT_DEPLOYMENT.md) · [Agent Enablement](docs/agent-enablement.md)
- [本地 API](docs/api/rdh2-api.md) · [实时进度架构](docs/architecture/REALTIME_PROGRESS_ARCHITECTURE.md)
- [运维手册](docs/operations.md) · [配置说明](docs/configuration.md) · [故障恢复](docs/recovery.md)
- [数据完整性检查](docs/data-integrity.md) · [数据源说明](docs/providers/)
- [MCP 接入](docs/mcp.md) · [平台支持](docs/platform-support.md)
- 本地应用：[审计](docs/rdh2/audit.md) · [架构](docs/rdh2/architecture.md) · [用户手册](docs/rdh2/user-guide.md) · [验收对照](docs/rdh2/acceptance.md)
- [变更日志](CHANGELOG.md)

## 许可证

MIT，详见 [LICENSE](LICENSE)。
