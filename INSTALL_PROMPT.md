# 让 Agent 安装 ResearchDataHub

把下面这段交给 Claude Code / Codex：

```text
请帮我安装并配置 ResearchDataHub（科研数据获取基础设施）：
仓库 https://github.com/Neiyako/ResearchDataHub

1. git clone 到 ~/ResearchDataHub（已存在则跳过），cd 进去。
2. macOS/Linux: ./scripts/install.sh
   Windows:     .\scripts\install.ps1
3. 注册 MCP（以 Claude Code 为例）：
   claude mcp add --transport stdio --env RDH_ROOT="$HOME/.rdh" rdh-mcp -- rdh-mcp
   Codex 用：codex mcp add rdh-mcp --env RDH_ROOT="$HOME/.rdh" -- rdh-mcp
   其它客户端见 docs/agents/overview.md；初始化可用：rdh agent bootstrap
4. 安装 Skills：bash scripts/install_skills.sh
   Windows：.\scripts\install_skills.ps1
5. 启动本地下载中心：rdh app open
6. 重启客户端，确认 MCP 工具可见。

不要向我索要任何密码或 token；需要凭据时教我自己在终端设置。
```

## 装完之后

直接描述需求即可，例如：

> 获取 2024 年 1 月中国区域的 ERA5 小时 2 米气温与风场，先检查数据源和我的配置，
> 给出计划，不要立即下载。

Agent 会走：

```text
搜索数据源 → 检查数据集能力 → 检查环境 → 引导配置凭据
→ 校验请求 → 估算规模 → 生成计划 → 等用户确认 → 下载
→ 完整性校验 → 交付到目标目录 + 返回 Manifest
```

## 需要凭据时

Agent 不会向你索要密码/token。它只告诉你：配什么、为什么、去哪拿、存到哪、怎么检查。
你自己在终端设置：

```bash
export CDSAPI_KEY="你的令牌"
export EARTHDATA_TOKEN="你的令牌"
export CDSE_CLIENT_ID="..."
export CDSE_CLIENT_SECRET="..."
```

然后运行 `rdh doctor` 重新检查。

## 手动安装

见 [Windows](docs/installation/windows.md)、[macOS](docs/installation/macos.md)、
[Linux](docs/installation/linux.md)。
