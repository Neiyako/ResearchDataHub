# RDH 本地部署指南（面向部署 Agent 与人）

本文描述**如何在本机把 ResearchDataHub（RDH）2.0 跑起来**，并把它接到外部 Agent
（Claude Code / Codex / OpenCode / 任意 MCP 客户端）。所有命令都在仓库根目录执行。

> 状态说明：本文只写**已经实现并能在本机复跑**的步骤。GEE 数据源、HTTP 方式挂载 MCP
> 等尚未实现的能力会在文中明确标注 `NOT_IMPLEMENTED`，不要向用户宣称可用。

---

## 0. 前置条件

| 依赖 | 版本 | 检查命令 |
|---|---|---|
| Python | ≥ 3.12（推荐 3.13） | `python3 -V` |
| Node.js | ≥ 20（构建前端需要） | `node -v` |
| git | 任意近期版本 | `git --version` |

磁盘：至少预留 20 GiB（`defaults.yaml` 的 `storage.free_space_floor_gb` 默认值）。

---

## 1. 安装后端

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[api,dev,sci]"
```

- `api`：FastAPI + uvicorn（本地应用必需）。
- `sci`：xarray / netCDF4（科学数据校验，可选但推荐）。
- `cds`：只在需要 CDS 下载时安装（`pip install -e ".[cds]"`）。
- 系统钥匙串（`pip install -e ".[keyring]"`）可选；缺席时自动退化为 0600 本地文件。

## 2. 构建前端

```bash
cd frontend
npm install
npm run build
cd ..
```

构建产物在 `frontend/dist`；后端存在时会直接托管（同源，无需 CORS）。

## 3. 初始化本地应用（一条命令）

```bash
rdh app init --check
```

它会**幂等**完成：

1. 创建/迁移 SQLite（`<storage.root>/.rdh/manifest*.db`，具体路径见输出）。
2. 创建存储根与子目录，并真实写入一次以证明可写。
3. 生成 **RDH Local API Key** → `<storage.root>/local_api_key`（0600）。
4. 创建 `ai/` 配置目录（AI Provider 与偏好）。
5. 探测 `http://127.0.0.1:8765/api/health`（服务未启动不是错误）。

机器可读输出：

```bash
rdh app init --json
```

返回字段包含 `app_url`、`api_base`、`health_url`、`storage_root`、`db_path`、
`local_api_key_path`、`sources_ready`、`mcp` 等。**不包含密钥本身**。

## 4. 启动服务

```bash
rdh-api                # 默认 127.0.0.1:8765
rdh-api --port 8765 --log-level info
```

- 默认只监听回环地址；`--allow-remote` 才会监听局域网（不推荐）。
- 打开 `http://127.0.0.1:8765/`。
- 开发模式：`cd frontend && npm run dev`（Vite 默认 5173，代理 `/api` 与 `/ws`）。

## 5. 同源入口

| 用途 | 路径 |
|---|---|
| 前端应用 | `/` |
| REST API | `/api/...` |
| 健康检查（公开） | `/api/health` |
| WebSocket 下载快照 | `/ws/downloads` |
| OpenAPI 文档 | `/docs` |
| MCP | **stdio**：`rdh-mcp`（`NOT_IMPLEMENTED`：HTTP `/mcp` 挂载） |

## 6. Local API Key

- 文件：`<storage.root>/local_api_key`，内容形如 `rdh_...`，权限 0600。
- 外部程序访问 `/api/*` 必须带：

```bash
curl -s -H "X-RDH-Key: $(cat ~/.rdh/local_api_key)" http://127.0.0.1:8765/api/health
# 或
curl -s -H "Authorization: Bearer $(cat ~/.rdh/local_api_key)" http://127.0.0.1:8765/api/providers
```

- 浏览器（同源页面）不需要手动提供：请求带 `Sec-Fetch-Site: same-origin`，由浏览器写入、
  页面脚本无法伪造。跨站页面（`cross-site`）会被拒绝。
- 查看/轮换密钥：

```bash
rdh app key            # 只显示路径与掩码
rdh app key --show     # 显示完整值（明确动作）
rdh app rotate-key     # 生成新密钥；重启服务后旧密钥失效
```

- **它和第三方 AI 的 API Key 是两回事**：本密钥由 RDH 生成，保护本地服务；第三方 Key
  由用户从厂商获取，用于调用 AI，存在系统钥匙串或 0600 文件里。两者都不要互相混用。

## 7. 连接 MCP 客户端（stdio）

RDH 的 MCP 服务器是 stdio 传输，可执行文件为 `rdh-mcp`。常见客户端配置：

```json
{
  "mcpServers": {
    "rdh": {
      "command": "rdh-mcp",
      "args": []
    }
  }
}
```

Claude Code 也可以直接：

```bash
claude mcp add rdh -- rdh-mcp
```

验证：让客户端列出工具，应看到完整工具目录（含 `submit_acquisition` 与工作区记忆
`recall_workspace_memory` / `remember_workspace_memory`）。RDH 2.0 的计划确认与下载派发
可走 REST API 或 MCP；CLI 等价入口是 `rdh task submit <plan_id>`——它只负责入队并交给
独立 `rdh-api` 后台执行，健康检查通过后立即返回。

## 8. 配置 AI Provider

打开应用 →「AI 服务」：

1. 选择厂商（OpenAI / Anthropic / DeepSeek / 智谱 GLM / Moonshot Kimi / 阿里云百炼 /
   SiliconFlow / 自定义）。
2. 粘贴该厂商的 API Key。
3. 点「测试连接并获取模型」——模型列表由厂商 `GET /models` 实时返回，**RDH 不预置模型名**。
4. 选择模型 → 保存。首个 Provider 自动成为默认 Planner Provider。
5. 高级设置（折叠）：自定义 Base URL、协议、超时、max tokens、temperature。

也可以只用 CLI/REST（Agent 场景）：

```bash
KEY=$(cat ~/.rdh/local_api_key)
curl -s -X POST http://127.0.0.1:8765/api/providers/presets/discover \
  -H "X-RDH-Key: $KEY" -H "content-type: application/json" \
  -d '{"api_key":"<第三方Key>","protocol":"openai-compatible","base_url":"https://api.deepseek.com"}'
```

> 部署 Agent **不能**声称替用户创建了任何第三方账号或密钥；必须由用户在向导里输入。

## 9. 数据源状态

`configs/sources.yaml` 决定启用哪些数据源适配器；缺失时应用仍可启动，但规划/执行接口会
返回结构化错误。当前实现：

| 数据源 | 状态 |
|---|---|
| CDS（Copernicus） | 适配器已实现，凭据需用户提供（`CDSAPI_KEY` 等） |
| NCAR（GDEX） | 适配器已实现 |
| GEE（Google Earth Engine） | `NOT_IMPLEMENTED`（本轮未接入） |

真实取数需要在用户确认后执行；部署阶段只做**连通性与配置检查**，不批量下载。

## 10. 健康检查清单（部署完成判定）

```bash
rdh app init --check           # 目录/数据库/密钥/可写
curl -s http://127.0.0.1:8765/api/health
KEY=$(cat ~/.rdh/local_api_key)
curl -s -H "X-RDH-Key: $KEY" http://127.0.0.1:8765/api/providers
curl -s -H "X-RDH-Key: $KEY" http://127.0.0.1:8765/api/planning/benchmarks   # 测速记录（可为空）
```

全部返回 200 且无异常，才算部署完成。

## 11. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `401 LOCAL_AUTH_REQUIRED` | 外部程序没带密钥 | 加 `X-RDH-Key` 或 `Authorization: Bearer` |
| 打开页面是安装说明 | 没有 `frontend/dist` | `cd frontend && npm run build` |
| `数据源配置未就绪` | 缺 `configs/sources.yaml` 或环境变量 | 配好 `sources.yaml` 后重启 |
| `测试连接` 超时 | 网络/代理/厂商不可达 | 检查代理设置；RDH 不会自动改系统网络配置 |
| 端口占用 | 8765 被占用 | `rdh-api --port 8766` |
