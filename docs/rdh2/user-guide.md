# RDH 2.0 用户手册

> 面向使用者：安装、配置、制定计划、审核、执行、查看验证结果。
> 架构与实现状态见 [`architecture.md`](architecture.md)；验收证据见 [`acceptance.md`](acceptance.md)。

---

## 1. 环境要求

* Python **3.12+**（开发机验证 3.13）
* Node.js **20+**（仅构建前端；验证 24）
* macOS / Linux（Windows 未验证）

## 2. 安装

```bash
# 后端（含 API、CDS、科学数据检查、开发工具）
pip install -e ".[api,dev,sci,cds]"
# 可选：系统钥匙串（推荐，用于保存 AI API Key）
pip install keyring

# 前端
cd frontend
npm install
npm run build
```

`npm run build` 的产物在 `frontend/dist`，由后端直接托管（同源，无需单独部署）。

初始化本地应用（幂等）：

```bash
rdh app init --check
```

它会创建数据库与存储目录、生成 **RDH Local API Key**（`<storage.root>/local_api_key`，
权限 0600），并探测服务是否已启动。查看密钥位置用 `rdh app key`；轮换用
`rdh app rotate-key`（重启服务后生效）。

## 3. 配置

### 3.1 存储与并发：`configs/defaults.yaml`

关键项：

```yaml
defaults:
  storage:
    root: "~/.rdh"          # 数据/状态根；可指向外置盘或 NAS 挂载点
    raw_dir: raw
    staging_dir: staging
    quarantine_dir: quarantine
    temp_dir: temp
    archive_dir: archive
    free_space_floor_gb: 20.0
  concurrency:
    workers: 4
    per_source_limit: 2
  retry:
    max_attempts: 3
```

修改后无需重启后端读取新值？**需要**——启动时加载配置；修改后重启 `rdh-api`。

### 3.2 数据源：`configs/sources.yaml`

从 `configs/sources.example.yaml` 复制，按提示设置环境变量（例如 `CDSAPI_KEY`）。
数据源配置缺失不会阻止应用启动，但规划/执行接口会返回明确错误，界面顶部会提示原因。

### 3.3 AI 服务

打开「AI 服务」页面：

1. 选择厂商（OpenAI / Anthropic / DeepSeek / 智谱 GLM / Moonshot Kimi / 阿里云百炼 /
   SiliconFlow / 自定义）。
2. 粘贴该厂商的 API Key，点「测试连接并获取模型」。
3. 从返回的模型列表里选一个，点保存。首个服务自动成为默认规划服务。
4. 高级设置（默认折叠）里才能改 Base URL、协议、超时、max tokens、temperature。

模型名不写死在代码里——厂商迭代很快，写死的清单会变成错误推荐，所以一律运行时拉取。
不配置 AI 也可以直接编写/导入计划（JSON），校验与执行完全可用。

API Key 不会出现在页面响应、日志或计划文件里；优先写入系统钥匙串，
没有钥匙串时写入 `<storage.root>/ai/secrets.json`（权限 0600）。

## 4. 启动与停止

```bash
# 启动（默认只监听 127.0.0.1:8765）
rdh-api

# 等价写法
python -m researchdatahub.api.app --port 8765

# 指定配置
rdh-api --config configs/defaults.yaml --sources configs/sources.yaml --root /Volumes/data/rdh

# 监听非回环地址必须显式授权（会暴露给同网络的其他设备）
rdh-api --host 0.0.0.0 --allow-remote
```

浏览器打开 <http://127.0.0.1:8765>。停止：在终端按 `Ctrl-C`。
**停止后端不会删除任何任务状态**；下次启动会继续领取未完成任务。

访问控制：`/api/*` 与 `/ws/*` 默认要求 Local API Key。同源网页（浏览器里打开的应用）
自动放行；外部脚本 / Agent 必须带上：

```bash
curl -H "X-RDH-Key: $(cat ~/.rdh/local_api_key)" http://127.0.0.1:8765/api/providers
```

`/api/health` 与静态资源保持公开，便于外部探活。

开发模式（热更新）：

```bash
cd frontend && npm run dev    # http://localhost:5173，已代理 /api 与 /ws
```

## 5. 完整工作流

### 5.1 制定计划（AI Planning Studio）

1. 左侧进入「AI 助手」：左边是历史会话，右边是对话区；右上角「模型设置」可选 Provider、模型与路线策略。
2. 用自然语言描述需求，例如：
   > 获取 2010、2012、2015 年 5—9 月青藏高原区域（25–40°N，70–105°E）ERA5 云水数据，
   > 逐小时，37 个气压层，变量 clwc、ciwc、crwc、cswc，另加 sp。
3. 回答是流式输出的；模型会先调用本地工具核实事实（数据源状态、网络、存储、下载任务），
   每次调用在气泡下方显示一张工具卡片（名称、结果摘要、可展开的参数）。
4. 模型可能先追问（`action=clarify`）；补充信息后继续。
5. 生成草稿后，右侧会显示变量、时间、空间、层级、候选路线、请求数量与目录规划。
6. 计划会以卡片形式出现在对话里，可直接「确认并开始下载」，或「先审核再派发」。

> **人工控制点**：计划卡片按「本地校验 → 人工确认 → 创建下载作业」执行，校验不通过
> 不会开始下载。模型还可以通过 `propose_action` 提议改代理、切换默认 AI 服务或派发
> 已存在的计划，但只会生成一张**确认卡片**；你点「确认执行」之前什么都不会发生。

常见对话示例：

* 「为什么 NCAR 连不上？」→ 模型调用 `test_source_connection` 与 `probe_network`，给出原因与下一步。
* 「把代理关掉」→ 模型提议 `set_proxy`，出现审批卡片，确认后写入本地 `network.json`。
* 「下载 ERA5 …」→ 模型先查环境，再返回计划卡片；确认后进入下载中心。

### 5.2 审核与确认

在计划详情页：

1. **路线证据（本地）**：点「探测全部路线」做能力检查与低字节量探活；
   如果该路线有小型公开测试文件，填入 URL 后点「对已选路线做资格验证」执行真实吞吐基准。
   结果写入本地路线经验库（`<存储根>/routes.json`）。
2. **校验**：
   * 「校验（draft）」：允许"尚未验证"以 WARNING 形式通过；
   * 「严格校验（confirm）」：未资格验证的路线、待确认断言、存储不可用都会变成 ERROR。
3. 「确认计划」：系统会**再跑一次严格校验**，并要求计划自报的路线状态与本地经验记录**一致**。
   计划里手写 `QUALIFIED` 不能替代证据；没有本地记录会直接拒绝。
   通过后生成不可变 `CONFIRMED` 版本，并固化每个请求的目标路径。确认后计划不可编辑。

> 默认探针不下载科研数据，也不会凭空证明变量/格式能力；没有基准时路线不会被授予
> `QUALIFIED`。这会让大规模下载被拦下——这是设计意图，不是故障。

### 5.3 下载中心（第三轮重构）

侧栏只有五项：**首页 / 下载中心 / AI 助手 / 数据源 / 设置**。
原来的「验证报告」「高级诊断」「计划列表」独立页面已合并，不再单独占导航。

下载中心以**用户任务**为单位，一个科研需求一条卡片（不是几十个文件级任务）：

* 标题自动生成：`产品 · 关键变量 · 时间范围`（如 `ERA5 · clwc, ciwc 等 3 个变量 · 2010–2013`）；
  完整计划标题保留在详情里。
* 卡片显示：状态、总进度、文件完成数 / 总数、实时速度、总大小、数据源、
  **完整性验证结论**、失败 / 重试数、创建与完成时间。
* 支持搜索、按状态 / 数据源筛选、按时间或名称排序、按数据集或数据源分组、折叠分组、批量选择。
* 「移除记录」= 软删除（可恢复，不动磁盘）；「清理文件」= 删字节（保留下载记录与校验历史）。
  两者是不同按钮，界面会分别确认。

### 5.4 任务详情（含验证结果）

点「查看详情」进入任务页：

* **结论**：`x / y 文件成功`，异常文件数与原因；
* 用户原始需求（来自对话原文）、数据集与参数、最终数据源、下载计划；
* 最终存储位置与每个目标文件的完整路径；
* 文件列表与**每个文件的校验状态**；异常文件清单；重试记录；
* 「底层任务与事件」默认折叠，需要排障时才展开。

下载完成后**自动验证**，不需要再打开任何验证页面或点验证按钮。
校验结论直接出现在卡片与详情里：`下载完成` / `下载完成，但存在异常` / `下载失败`。
「重新验证」会重跑完整性链并**追加**新报告，历史报告一条不删。

### 5.5 设置：存储位置由你决定

「设置 → 存储」：

1. 直接输入或粘贴绝对路径（macOS `/Volumes/...`、Windows `D:\...`、Linux `/mnt/...`）。
2. 「浏览文件夹」是后端真实读取文件系统的一级目录（不是模拟选择器）。
3. 「检查路径」返回结构化结论：可用 / 不存在（确认时创建）/ 只读 / 无写权限 /
   空间不足 / 路径非法 / 磁盘不可用（未挂载），并显示剩余空间、挂载点、是否外置卷。
4. 「创建目录」按需创建；「保存为默认位置」把它设为**新下载**的默认位置。

约定：

* 改默认位置**不会**移动历史文件，也**不会**影响正在下载的任务——已确认计划使用
  确认时冻结的路径快照。
* 应用状态（数据库、日志、AI 配置）始终在启动时的状态根下，不随数据位置变化。
* 已有数据的迁移仍在同一页的「迁移已有数据」：先演练，再执行；复制后重算 sha256 一致才替换。

### 5.6 数据源：每个源独立启停

「数据源」页顶部三张卡片（NCAR / CDS / GEE）给出配置状态与一次真实连通性测试。
下方「运行状态（数据源隔离）」逐源显示：

| 列 | 含义 |
|---|---|
| 状态 | 正常 / 有失败 / 熔断中 / 已暂停 |
| 队列 | 该源等待中的任务数 |
| 在途 | 该源正在执行的任务数 |
| 失败 / 重试 / 限流 | 该源独立的计数 |

每个源都有自己的「暂停 / 恢复」。暂停一个源，其它源继续下载；某个源连续失败会
**只熔断它自己**。网络与代理配置已移到「设置 → 网络与代理」。

### 5.7 用 AI 排查问题

诊断不再是一个独立页面，全部走 AI 助手：

* 「NCAR 下载突然很慢，帮我查一下」
* 「为什么这批文件下载失败？」
* 「帮我测试三个数据源」
* 「CDS 连不上，检查一下配置」
* 「我的外置硬盘是不是没有挂载？」
* 「这次 ERA5 下载是否完整？」
* 「帮我找出失败文件并重新下载」
* 「看看当前哪个数据源速度最快」

AI 会调用后端真实工具（数据源指标 / 队列 / Worker、失败文件、存储诊断、网络测速、
完整性诊断），回答格式固定为：**结论 → 原因 → 影响范围 → 建议动作**，技术细节按需展开。
有副作用的动作（改代理、改存储位置、重试失败文件、暂停源、清理文件、移除记录）
一律先出确认卡片，点了才执行。

## 6. CLI 与 MCP（保持可用）

原有入口未改动：

```bash
rdh config validate
rdh plan create examples/era5-request.yaml
rdh task run --plan-id <plan_id>
rdh report generate --request-id <request_id>
rdh-mcp        # stdio MCP Server，18 个工具不变
```

新增本地应用命令（不影响既有命令）：

```bash
rdh app init [--json] [--check]   # 初始化 DB/目录/密钥，可选探测服务
rdh app key [--show]              # 显示密钥位置与掩码
rdh app rotate-key                # 轮换 Local API Key（重启后生效）
```

新的计划工作室数据（`studio_plans` 等）与执行数据（`tasks` / `files`）在同一个 SQLite 库，
可以通过 `rdh db status` 查看 schema 版本（应为 3）。

## 7. 配置文件示例

AI Provider（界面保存后的形态，**不含密钥**）：

```json
{
  "provider_id": "deepseek",
  "label": "DeepSeek",
  "protocol": "openai-compatible",
  "base_url": "https://api.deepseek.com/v1",
  "default_model": "deepseek-chat",
  "models": ["deepseek-chat"],
  "api_key_ref": "keyring:deepseek",
  "timeout_seconds": 60.0,
  "max_output_tokens": 4096,
  "temperature": 0.2,
  "supports_temperature": true
}
```

计划 JSON（`POST /api/plans/drafts` 的 `plan` 字段）由对话生成，也可手工构造；
全部字段定义见 `src/researchdatahub/studio/models.py::DownloadPlan`。

## 8. 故障排查

| 现象 | 原因与处理 |
|---|---|
| 顶部提示"数据源配置未就绪" | `configs/sources.yaml` 缺失或环境变量未设置；按提示导出变量后重启 |
| Provider 测试失败：`ai.unauthorized` | Key 错误或无权限；重新保存 Key |
| 计划校验报 `route.capability_unknown` | 路线尚未 probe/qualify；这是"未验证"而非"失败"，执行 probe 后再确认 |
| 确认报 `route.unverified_route` | 本地经验库没有该路线记录；先在「路线证据」探测/资格验证 |
| 确认报 `route.claim_mismatch` | 计划自报的 qualification/capability 与本地记录不一致；重新从 discovery 生成计划 |
| 确认报 `storage.path_unusable` | 存储根不可写或空间不足；换盘或在计划里覆盖存储根 |
| 下载不开始 | 查看作业状态与 `last_error`；数据源凭据、网络、目标路径都会在这里体现 |
| 迁移报"仍有未完成任务" | 先暂停或等待该请求的任务结束 |

## 9. API 一览（供脚本/自动化）

完整 OpenAPI：<http://127.0.0.1:8765/docs>

```
GET  /api/health
GET  /api/system/dashboard
GET  /api/providers              POST /api/providers
PATCH/DELETE /api/providers/{id}  POST /api/providers/{id}/test
GET  /api/providers/{id}/models
POST /api/conversations          GET /api/conversations/{id}
POST /api/conversations/{id}/messages
GET  /api/plans                  POST /api/plans/drafts
GET/PUT /api/plans/{id}          POST /api/plans/{id}/validate
POST /api/plans/{id}/confirm     POST /api/plans/{id}/reject
POST /api/plans/{id}/routes/probe
POST /api/plans/{id}/routes/qualify
GET  /api/plans/{id}/versions    GET /api/plans/{id}/validations
GET  /api/plans/{id}/storage-preview
POST /api/jobs                   GET /api/jobs
POST /api/jobs/{id}/stop
GET  /api/downloads/snapshot     GET /api/downloads/tasks
POST /api/downloads/tasks/{id}/{pause|resume|cancel|retry}
PATCH /api/downloads/tasks/{id}/priority
GET  /api/sources                GET /api/sources/policy
GET  /api/storage/config         POST /api/storage/validate
GET  /api/storage/usage          POST /api/storage/migrate
POST /api/benchmarks             GET /api/benchmarks
GET  /api/validation/{request_id}
WS   /ws/downloads[?plan_id=...]
```
