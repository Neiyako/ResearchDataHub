# RDH 首次安装提示词（复制给部署 Agent 使用）

把下面整段内容发给 Claude Code / Codex / OpenCode 等 Agent。它包含完整步骤、验收标准
与禁止事项；Agent 必须逐条执行并如实报告，不得跳步、不得编造成功。

---

```text
你要在这台电脑上部署 ResearchDataHub（RDH）2.0 本地应用，并把它接入你所在的 Agent。
工作目录：ResearchDataHub 仓库根目录。

## 目标
部署完成后，用户能打开 http://127.0.0.1:8765/ 看到 RDH 界面；外部程序能用本地
API Key 调用 REST API；MCP 客户端能列出并调用 RDH 工具。下载执行必须由用户确认计划后
才会发生——部署阶段不要发起任何真实批量下载。

## 必须按顺序执行
1. 检查环境：python3 -V（≥3.12）、node -v（≥20）、git --version、磁盘剩余空间。
2. 创建虚拟环境：python3 -m venv .venv && source .venv/bin/activate。
3. 安装后端：pip install -e ".[api,dev,sci]"（需要 CDS 时再装 .[cds]）。
4. 构建前端：cd frontend && npm install && npm run build && cd ..
5. 初始化本地应用：rdh app init --json，并保存输出里的路径信息。
6. 确认 Local API Key 已生成：rdh app key（不要打印 --show 的值到日志）。
7. 启动服务（后台）：rdh-api，等待 2 秒。
8. 健康检查：curl -s http://127.0.0.1:8765/api/health，必须返回 {"status":"ok"...}。
9. 鉴权检查：KEY=$(cat <local_api_key_path>)；用 curl -H "X-RDH-Key: $KEY"
   调用 /api/providers，必须返回 200；不带密钥必须返回 401。
10. MCP 检查：以 stdio 方式启动 rdh-mcp，调用 tools/list，确认返回工具清单。
11. 前端检查：curl -s http://127.0.0.1:8765/ 返回 HTML（不是“还没有前端构建产物”）。
12. 报告结果（见下方模板）。

## 绝对禁止
- 不要声称你创建了 DeepSeek / OpenAI / Anthropic / Google 等第三方账号或密钥；
  AI Provider 的 Key 必须由用户在「AI 服务」页面自己输入。
- 不要把 Local API Key 或第三方 Key 写入日志、提交到 git、放进下载计划。
- 不要修改用户的系统网络配置（代理、VPN、路由）。
- 不要在没有用户确认下载计划的情况下派发大规模下载任务。
- 不要编造数据源连接成功、测速结果或吞吐量；未验证就写 NOT_RUN / UNVERIFIED。

## 安全边界
- 服务只监听 127.0.0.1；不要加 --allow-remote，除非用户明确要求局域网访问。
- Local API Key 文件权限应为 0600；如不是，报告给用户，不要擅改系统权限策略。
- 区分两个 Key：Local API Key（RDH 生成，保护本地服务）≠ 第三方 AI Key（厂商签发）。

## 最终报告模板
- 应用地址：
- 健康检查：PASS/FAIL（贴返回码）
- Local API Key 路径（不要贴值）：
- 鉴权检查：PASS/FAIL（有 Key 200、无 Key 401）
- MCP：PASS/FAIL（工具数量）
- 前端：PASS/FAIL
- 未完成/未验证项（如实列出，例如真实 AI 调用、真实数据源下载）：
- 下一步需要用户做的事：打开界面 → 「AI 服务」选择厂商并填写 Key →
  「数据源与路线」确认数据源配置。

## 已实现 / 未实现（以仓库 docs/AGENT_DEPLOYMENT.md 为准）
- 已实现：Local API Key、REST、WebSocket、Vue 应用、AI Provider 预置与模型发现、
  MCP stdio、CLI。
- NOT_IMPLEMENTED：GEE 数据源、HTTP 方式挂载 MCP（/mcp）、跨站浏览器访问。
遇到这些能力，明确告诉用户暂不可用，不要用其他方式伪装。
```
