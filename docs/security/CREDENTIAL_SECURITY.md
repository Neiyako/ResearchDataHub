# 凭据安全

## 1. 四类凭据，互不通用

| 类别 | 用途 | 谁生成 | RDH 存放位置 | 浏览器能看到吗 |
| --- | --- | --- | --- | --- |
| A. AI Provider 凭据 | 对话、规划、诊断 | 用户在服务商平台申请 | `keyring:rdh:<id>` 或 `<ai_home>/secrets.json`（0600） | 否，只看到 `has_secret` |
| B. 科研数据源凭据 | 下载 NCAR / CDS 数据 | 用户在数据平台申请 | `configs/sources.yaml` 的 `env:` 引用 → 操作系统环境 | 否 |
| C. RDH Local API Key | 本机 Agent / MCP 访问 REST | RDH 自动生成（`rdh_` + 32 字节随机） | `<ai_home>/local_api_key`（0600） | 不对浏览器暴露；浏览器走同源放行 |
| D. 可选集成凭据 | DBAS 等 | 用户自备 | 由对应集成管理 | 否 |

把 A 和 C 混为一谈，或把 B 当成 "API Key" 输入框，都会产生错误的心智模型与泄露面。

## 2. 威胁模型

| 威胁 | 防线 | 证据（代码 / 测试） |
| --- | --- | --- |
| 浏览器扩展或 XSS 读取长期 Key | Key 不进入 `localStorage` / `IndexedDB`；前端只发同源请求 | `services/settings.ts`（apiKey 为常量）；浏览器实测 `localStorage` 为空 |
| Key 出现在聊天记录 | 会话落盘前深度丢弃 `api_key`/`authorization`/`token` 等字段 | `chat/sessions.py::_scrub`；`test_sessions_round_trip_and_scrub` |
| Key 出现在日志 / 错误信息 | `HttpLLMClient.__repr__` 只含 provider id；错误摘要截断 400 字符且不含请求头 | `studio/llm.py`；`explain_provider_error` |
| 会话 id 路径穿越 | `^[A-Za-z0-9_-]{4,80}$` 白名单；非法 id 直接拒绝 | `ChatSessionStore._path`；`test_session_id_traversal_is_rejected` |
| 别的网页/进程调用本地 API | Local API Key 中间件：同源 `Sec-Fetch-Site` 或显式 `X-RDH-Key` | `api/local_auth.py`（既有能力） |
| 模型绕过 Service Layer 改数据 | 工具只经 `LocalToolbox`；副作用先 `propose_action` | `agent/prompt.py`、`api/toolbox.py` |
| 密钥残留 | 删除 Provider 时连带删除密钥 | `studio/providers.py::delete` |

## 3. 存储细节

* 首选系统钥匙串（macOS Keychain / Secret Service / Windows Credential Locker）；
  `keyring` 不可用时退化为 0600 文件，目录 0700。
* AI 配置 `providers.json` 只保存引用（`keyring:<id>` / `file:<id>`），即使文件泄露也无法还原密钥。
* 会话与附件目录 `<ai_home>/chat/` 同样 0700，文件 0600，写入采用临时文件 + `os.replace`。
* 附件：单文件 8 MiB、总量 512 MiB；文本类内容才会进入模型上下文，二进制只传文件名。

## 4. 接口返回面

`GET /api/ai/chat/v1/status`、`/api/providers` 等接口只返回：

```json
{ "provider_id": "deepseek", "has_secret": true, "credential_backend": "keyring" }
```

不返回密钥、不返回密钥长度、不返回密钥前缀。`verifyApiKey` 的前端实现改为查询本机状态，
不再把 Key 发到任何地方。

## 5. 残余风险（未消除，需知悉）

1. **同源 UI 与 API 同进程**：能读本机文件系统的恶意程序仍可读取钥匙串或 `secrets.json`。
   这是本地应用的固有限制，RDH 的防护目标是"浏览器侧不泄露 + 磁盘上不明文"。
2. **自定义 Base URL**：用户填中转站时，请求会经过第三方。RDH 不做安全背书，
   只在高级设置里提示这一点。
3. **数据源凭据仍走环境变量**：没有做界面录入与独立加密存储；完整生命周期与
   通道级脱敏矩阵见 [凭据](../configuration/credentials.md) 与本文第 7 节。
4. **日志级别**：`--log-level debug` 下第三方库（如 httpx）可能打印请求元数据；
   默认 `info` 不打印请求头。

## 7. 科研数据源凭据（B 类）生命周期

| 变量 | 用途 | 存放 | 传递 | 进入日志/DB？ |
| --- | --- | --- | --- | --- |
| `CDSAPI_KEY` | CDS 个人访问令牌 | 操作系统环境；配置仅 `env:` 引用 | `cdsapi` 客户端请求头（TLS） | 否；日志过滤器与错误信封统一打码 |
| `CDSE_TOKEN` | CDSE 预签发 Bearer | 同上 | `Authorization: Bearer`（仅 https） | 否 |
| `CDSE_CLIENT_ID` / `CDSE_CLIENT_SECRET` | OAuth2 换 token | 同上 | 仅发往 token 端点；token 只存内存 | 否 |
| `EARTHDATA_TOKEN` | EDL Bearer | 同上 | `Authorization: Bearer`（仅 https） | 否 |
| `~/.netrc` | EDL 基本认证 | 用户主目录（由用户自行 `chmod 600`） | httpx 读取，不回显 | 否 |
| GEE Service Account | Export 任务 | `env:` 引用的 JSON 字符串或文件 | SDK 内部；不进任务记录 | 否 |

隔离规则：

* 每个适配器只解析 `sources.yaml` 中**自己**的 `credentials` / `env:` 引用；
* 没有进程级“当前凭据”单例，跨源读取在装配阶段即不可能；
* 令牌不进入 URL；跨源重定向剥离 `Authorization`，https 降级直接拒绝；
* `tools/list`、`get_environment_requirements`、`check_environment` 只暴露变量名与
  是否存在，不暴露值、长度或前缀。

`assets.origin_uri` 是唯一保留原始签名 URL 的位置（崩溃恢复/续传所需），数据库文件与
WAL/SHM 权限为 `0600`；所有对外视图（MCP / REST / 前端 / 计划扩展 / 文件记录）都会
再次 `redact_url`。这一残余面在 [凭据](../configuration/credentials.md) 中有说明。

## 6. 轮换与撤销

| 操作 | 方式 | 结果 |
| --- | --- | --- |
| 替换 AI Key | 「凭据与连接」→ 更换服务商/Key | 新 Key 覆盖旧引用；旧密钥条目被删除 |
| 删除 Provider | 设置 → AI 服务 → 删除 | 配置与密钥一并删除 |
| 轮换 Local API Key | 删除 `<ai_home>/local_api_key` 后重启服务 | 新 Key 生成，旧 Key 立即失效 |
| 撤销第三方 Key | 在服务商控制台撤销 | RDH 下次调用返回 401，界面提示"无法通过认证" |
