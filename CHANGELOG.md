# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 结构，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [1.5.0] — 2026-12-08

本版把 GEE Export 适配器补齐到可配置、可分类失败的完整链路，并集中处理运行时可靠性
与安全边界：中断不再丢进度，下载期间系统不休眠，凭据不再进入日志、MCP/REST 视图或
SQLite 读取结果。MCP 工具目录统一为 42 个工具并附带协议测试。

### Added

- **GEE Export 完整链路**（`researchdatahub.sources.gee`）：`DatasetRequest` 翻译为
  `GeeExportSpec`，走 `submit → poll → result` 生命周期；支持 Service Account JSON
  （路径或环境变量内容）与 OAuth authorized-user JSON，凭据只在本机读取。
- **新访问路径 `gee_export`**：GEE 产物是 Export 任务（Drive / Cloud Storage），
  计划器将其与 `cds_api` 一样视为服务端生成型路由，`gs://` 结果地址视为可获取产物。
- **类型化 GEE 配置**（`GeeSourceConfig`）：`project`、`service_account_file` /
  `service_account_env` / `oauth_credentials_file`、`export_destination`、
  `gcs_bucket`、`drive_folder`、`scale_meters`、`file_format`、`asset_ids`、
  `asset_kinds`、`collection_reducer`、`band_names`。
- **GEE 结构化失败分类**：`missing_dependency` / `missing_credentials` /
  `missing_project` / `authentication` / `permission` / `dataset_not_found` /
  `export_failed` / `timeout` / `artifact_size_unknown` / `unsupported_asset_kind` /
  `invalid_response`，写入 `detail["gee.classification"]`；产物大小未知时拒绝把 0 当成已知大小。
- **下载防挂起/防休眠**：`rdh-api` 与 `rdh task run` 在下载进行时持有系统级电源断言
  （macOS `caffeinate`、Windows `SetThreadExecutionState`、Linux `systemd-inhibit` /
  `gnome-session-inhibit`），结束后自动释放；下载中心在任务运行时申请浏览器
  Screen Wake Lock，并显示前后端两层防休眠状态。`RDH_KEEP_AWAKE=0` 可整体关闭。
- **工作区记忆**：`recall_workspace_memory` / `remember_workspace_memory`；任务前后强制检索/
  记录失败与最优路径，运行汇总自动复盘到 `<storage.root>/agent/workspace-memory.jsonl`。
- **`rdh task submit <plan_id> --open-ui`**：入队 → 独立 `rdh-api` 后台执行 → 健康检查通过
  后返回；`submit_acquisition` 同样交接后台执行，派发即停但下载继续。
- **统一 MCP 工具目录**：42 个工具、真实注解与协议测试；`rdh-mcp` 不再按场景拼装不同视图。
- **CI 质量门禁**：覆盖率下限（75%）、前端构建产物同步检查、依赖漏洞扫描与密钥扫描。
- **官方站点**：`website/` 静态站（中英文首页、ERA5 指南、FAQ、`llms.txt`/`llms-full.txt`、
  sitemap 与结构化数据），由 GitHub Pages 自动部署。
- 文档：`docs/guides/DATA_SOURCE_SETUP.md` GEE 章节、
  `docs/architecture/GEE_EXPORT_ROUTE.md`、`docs/configuration/credentials.md` 凭据生命周期、
  `docs/reports/SECURITY_UPGRADE_ACCEPTANCE.md` 验收证据。

### Changed

- `sources/registry.py` 注册 `"gee"` 工厂；`source_setup` 的 GEE 预置改为
  `implemented=true`，未配置 project / 凭据引用时显示「未配置（缺少凭据）」。
- `mcp` 额外依赖提升为 `mcp>=2.3,<3`（顶层 `mcp_types` 与 `Server(...)` 回调接口）。
- pytest-timeout 改为按平台自动选择 signal/thread；Windows 磁盘枚举使用
  `shutil.disk_usage` 回退，枚举失败写入 warning 日志而不是静默清空。
- `CITATION.cff` 的 `url` 指向官方站点；版本统一为 **1.5.0**，
  发布说明见 `docs/releases/v1.5.0.md`。

### Fixed

- `--root` 现在同时改写 `defaults.storage.root`，Manifest 与 raw/staging 不再分居两个根（#9）。
- NCSS 等生成型端点支持显式 `transfer.dynamic_size`：不再比较 HEAD/GET 精确大小，
  但仍以 GET Content-Length 校验落盘字节；未知大小不再伪装成 0（#10）。
- 完整性校验改为逐资产变量集合，并支持原生变量名大小写/别名桥接；请求级变量覆盖单独聚合（#11）。
- 中断 `task run`/进程退出时在途任务回到 `RETRY_WAIT`；同机已退出 worker 的租约可立即回收；
  新增 `rdh task recover`（#12）。
- 重新规划时旧计划标记 `SUPERSEDED`，未执行任务进入终态，下载中心默认隐藏历史计划（#13）。
- 完整性期望改为采用远端声明的 size/checksum；可续传 `.part` 在尝试边界取消与探测失败时保留。
- 拒绝符号链接 raw 目标与非完全一致的迁移覆盖；路由证据绑定
  dataset/source/transport/adapter，计划版本受保护。
- 已完成 CDS/GEE 结果资产不再被拆分；修复 CDS 跨午夜小时。
- 修复 FastAPI 204 路由导致本地 API 无法启动；修复 Windows 磁盘回退、事件顺序、
  交付门禁与 MCP 计划作用域。

### Security

- 本地 API 认证绑定 loopback Host；仅在 `--allow-remote` 时要求 API Key。
- 移除 WebSocket 查询参数令牌；API 日志中的本地密钥脱敏。
- 校验 DBAS 解释器与项目根；探测副作用移到 POST。
- 在环境变量展开前拒绝 sources 配置中的字面量凭据。
- 源凭据在日志、错误、MCP/REST 视图、计划与 SQLite 读取器中统一脱敏。
- 校验传输目标、重定向、响应大小、续传校验器与取消边界。

### Known Limitations

- 真实 GEE 认证、Export 提交与 Drive/GCS 产物查询在本工作区**未执行（NOT_RUN）**；
  需要用户提供 Google Cloud 项目与 Service Account 后才可验证。
- 真实 CDS/Earthdata/CDSE 受保护资源下载未在本版重新执行。
- Windows CI 矩阵仍有已知平台测试失败（权限模型与平台 API 差异，继承自 1.4.0）；
  本版未在真实 Windows 环境人工验证。

## [1.4.0] — 2026-11-30

本版把 RDH 2.0 本地应用（Vue 下载中心 + FastAPI）与 Agent Enablement 合并回主线，
取代仅含 CLI 的 1.3.0。

### Added

- **Vue 本地应用**：下载中心（`/downloads`）与系统页（`/system`），实时进度/速度/ETA、
  暂停/恢复/取消/重试、任务详情；WebSocket 推送与断线回放。
- **FastAPI 本地 API**：`rdh-api`（默认 `127.0.0.1:8765`）、Local API Key、
  REST/WS 接口，与 CLI/MCP 共用 Core service。
- **派发后自动打开下载中心**：`submit_acquisition(open_ui=true)` 会确保 `rdh-api` 运行，
  并在浏览器打开 `/downloads`；新增 `rdh app open` 手动入口。无桌面环境可用
  `RDH_OPEN_UI=0` 关闭自动打开。
- **Agent Enablement**：`rdh agent bootstrap|manifest|instructions|skills|environment|health|compatibility`；
  Scientific Profiles、Policy Engine、Capability Registry；8 个 canonical Skills。
- **数据源与工作台**：GEE Export 适配器、AI Provider 配置与官方聊天界面、DBAS 交接。

### Changed

- 版本统一为 **1.4.0**；发布说明见 `docs/releases/v1.4.0.md`。
- `submit_acquisition` 新增 `open_ui` 参数，返回 `handoff.ui` 与 `handoff.monitor`。
- 前端构建产物随 wheel 分发（`researchdatahub/_frontend`），`rdh app open` 开箱可用。

### Removed

- 继承 1.3.0 的开发产物清理：基准目录、开发报告、一次性脚本与死链。

### Known Limitations

- **本版未运行测试、安装验证或跨平台运行验证。**
- 真实 CDS/Earthdata/CDSE 受保护资源下载、GEE 真实 Export 未在本版重新验证。
- 前端源码变更后需要重新构建：`cd frontend && npm install && npx vite build`。

### 详细记录 · DeepSeek 官方聊天集成与凭据向导（第四轮盲测）

#### Added

- **集成官方 DeepSeek chat-demo**（v0.1.4，commit `cdf9617`，MIT）：以 React 岛屿方式挂载在
  Vue 的 `/assistant`，保留多会话、流式回复、编辑/重新生成/分支、Markdown/KaTeX/Mermaid、
  附件、中英文与明暗主题；上游 LICENSE 与说明完整保留（`frontend/src/chat/`）。
- **RDH Chat Adapter**（`researchdatahub.chat`）：`/api/ai/chat/v1/*` 提供 Anthropic 兼容的
  SSE 对话、附件与模型探测；Provider 选择、密钥注入、超时与错误分类全部由后端完成，
  浏览器不再持有任何 Provider Key。
- **Agent 运行时**（`researchdatahub.agent`）：参考 turn/step 生命周期，支持多步工具回路、
  `update_todo_list` 待办、同参数调用抑制（>2 次）、最大步数守卫与结构化工具失败；
  RDH 扩展内容块把工具调用/结果/步骤/待办渲染为可回看的执行轨迹。
- **能力登记表**：`SUPPORTED/UNSUPPORTED/UNKNOWN/NOT_CONFIGURED` 四态；UNKNOWN 不折叠成可用，
  不支持的工具调用会降级为纯对话；思考/搜索/语音/附件控件按能力显示。
- **会话迁移与服务端持久化**：官方 Session 结构落在 `<ai_home>/chat/sessions`（0700/0600，
  写入前深度脱敏）；旧规划对话一键导入；浏览器旧会话首次打开时上迁。
- **「凭据与连接」中心**（`/connections`）：AI / 科研数据源 / RDH Local API / 可选集成四类分开展示。
- **新手 AI 配置向导**：选服务商 → 官方入口 → 粘贴 Key → 测试并发现模型 → 保存；
  Base URL/协议/模型 ID 默认折叠在「高级设置」。
- **首次启动向导**：6 步、可逐步跳过、状态实时取自 `/api/setup/status`。
- 文档：`docs/architecture/DEEPSEEK_CHAT_INTEGRATION.md`、`AI_PROVIDER_ARCHITECTURE.md`、
  `docs/guides/AI_PROVIDER_SETUP.md`、`DATA_SOURCE_SETUP.md`、`FIRST_START_WIZARD.md`、
  `docs/security/CREDENTIAL_SECURITY.md`、`docs/testing/FOURTH_ROUND_TEST_REPORT.md`。

#### Changed

- `studio.llm` 流式客户端：支持空工具集（纯文本流）与 `reasoning_content`/`thinking_delta`
  推理增量，作为 agent 与「深度思考」展示的基础；原有调用方行为不变。
- Provider 预置目录新增 `capabilities`、`console_url`、`last_verified_at`，仍不写死模型 ID。

#### Security

- 前端不再保存或发送 AI Key（`localStorage` 实测为空）；会话文件深度丢弃凭据字段；
  会话 id 走白名单正则；附件与密钥目录 0700、文件 0600。

### 详细记录 · 第四轮（实时下载、磁盘选择器、DBAS 集成）

#### Added

- **事件驱动实时进度**：`progress/` 新增事件信封、进程内 `EventBroker`（序号/event_id/
  有界订阅）、250 ms 采样与 EWMA 速度/ETA、SQLite 生命周期事件日志；
  传输层 `on_progress` 接入 worker，WebSocket 改为「快照 + `since` 回放 + 事件推送」，
  不再每秒重读整库；前端按 `event_id` 去重、断线退避重连并保留 `lastSeq`。
- **磁盘选择器**：跨平台真实磁盘发现（macOS `diskutil`+`statvfs`、Windows `ctypes`、
  Linux `/proc/mounts`），结构化磁盘状态与容量、安装程序式两阶段 UI（先磁盘后目录）、
  目录浏览/创建/手动路径/剩余空间；后端拒绝 `..` 与符号链接逃逸。
- **RDH → DBAS 交接**：`RDH Dataset Export Manifest v1` JSON Schema；清单生成
  （确定性幂等、拒绝未验证文件与凭据字段）；DBAS CLI 客户端、交接状态表
  `dbas_imports`、`/api/integrations/dbas/*`；任务详情「DBAS 数据交接」与设置页配置。
- **DBAS 侧导入命令**：`dbas import rdh <manifest> --json`（reference/copy、逐文件
  SHA-256、幂等、v3 迁移、`dataset_manifests`/`dataset_integrity`）；
  `dbas dataset show` 展示文件/变量/维度/时间/空间/来源。
- **SQLite schema v5**：`progress_events`、`dbas_imports`（纯增量）。

#### Fixed

- 用户级视图对**没有 `rdh.plan_id` 扩展**的原始计划会丢失文件字节与完整性汇总
  （按 `request_id` 重算视图键导致与任务键不一致）。
- macOS APFS 卷容量曾优先采用 `diskutil` 的容器值（可用 0 B）；改为以 `statvfs`
  挂载文件系统为准，系统盘默认路径改为 `~/ResearchData`（根卷只读）。
- 手动输入路径后目录浏览未同步，导致「新建文件夹」落在旧目录。

### 详细记录 · 第三轮（产品精炼与架构纠正）

#### Added

- **用户级任务视图**：`api/task_view.py` 把文件级任务聚合为"一份计划一条任务"，
  标题自动生成（`产品 · 变量 · 时间范围`），派生状态 / 进度 / 速度 / 完整性结论；
  新端点 `/api/downloads/views`、`/api/downloads/views/{id}`；旧端点语义不变。
- **验证并入下载生命周期**：任务卡片与详情直接展示完整性结论；新增
  `integrity/revalidation.py`（重新验证追加报告、失败文件派生新任务重试）。
- **数据源隔离执行**：`scheduler/source_isolation.py` 每源独立线程组、并发额度、
  连接池与代理、限流窗口、熔断器、健康状态与指标；`claim_tasks(source_id=)`；
  `source_runtime` 表持久化按源暂停；`/api/sources/status` 与按源暂停/恢复端点。
- **存储位置用户可控**：`storage/settings.py` 提供运行时数据根设置（0600 文件）、
  结构化路径体检（7 种状态 + 空间 + 挂载/外置卷）、真实目录浏览、目录创建与结构预览；
  `/api/storage/settings|probe|browse|create-dir|preview`。
- **AI 诊断工具**：工具白名单 12 → 26，新增按源指标/队列/Worker、失败文件、任务错误、
  全源探测、按源测速、存储诊断与五个 `diagnose_*`；新增审批动作
  `retry_failed_files` / `pause_source` / `set_storage_root` / `cleanup_task_files` /
  `archive_task_record`。
- **SQLite schema v4**：`tasks.archived_at`（移除记录，软删除）、`files.deleted_at`
  （清理文件，保留记录）、`source_runtime` 表。纯增量，旧库可直接升级。

#### Changed

- **导航精简为五项**：首页 / 下载中心 / AI 助手 / 数据源 / 设置。独立「验证报告」
  「高级诊断」「计划列表」页移除（后者并入下载中心），旧路径保留重定向；
  网络与代理从数据源页移到设置页。
- 数据根与应用状态根分离：修改数据位置不再与数据库/日志位置耦合。

#### Fixed

- `toolbox.get_download_snapshot` 读取了不存在的字段（`bytes_total` /
  `rate_bytes_per_second`），始终返回 `null`。
- `cli/app_cmd.py` 调用 `render_error(err_console, exc)` 的参数错误（运行时会 TypeError）。
- `claim_tasks` 内层循环变量遮蔽 `source_id` 形参，加入源过滤后会造成
  `UnboundLocalError`。

### 详细记录 · RDH 2.0（2026-11-29）

#### Added

- **本地应用**：`api/`（FastAPI + WebSocket）与 `frontend/`（Vue 3 + TypeScript + Vite），
  覆盖总览、AI 规划工作室、计划审核、下载中心、数据源、Provider、存储、测速、验证九页。
- **计划工作室 `studio/`**：`DownloadPlan` 契约、证据分级（VERIFIED / DECLARED / INFERRED /
  UNSUPPORTED / NEEDS_CONFIRMATION）、本地校验器、不可变 `PlanVersion` 快照、人工确认闸门。
- **存储规划**：目录/命名模板、每请求 `StorageTarget` 预分配、空间探测；`storage/migration.py`
  提供 dry-run、校验和验证与失败回滚的安全迁移。
- **AI Provider 管理**：只保存凭据引用，优先系统钥匙串，退化时 0600 文件；前端与日志不返回明文。
- **多轮规划对话**：严格 JSON（`extra=forbid`）、路线由本地发现、AI 不生成 URL/路线/代码。
- **网络测速 `benchmark/`**：真实 DNS / TCP / TLS / TTFB / 吞吐 / 稳定性 / 并发吞吐，
  硬性字节上限与取消，历史持久化。
- **路由策略**：`bulk-first`（默认）/ `official-first` / `best-qualified` / `user-pinned` /
  `cds-restricted`；CDS 不再是默认入口，禁止策略下不会自动回退。
- **SQLite schema v3**：7 张新表（计划/版本/校验/存储目标/作业/对话/测速），只追加不改表。

#### Changed

- 应用启动等价于 `rdh db init`（建目录 + 幂等迁移），缺失目录不再报错退出。
- 新增可选依赖 `[api]`、`[keyring]` 与 `rdh-api` 命令；CLI 与 MCP 入口未改动。

#### Notes
- 真实 AI 厂商调用、真实 NCAR/CDS 取数为 `UNVERIFIED` / `NOT_RUN`（需用户凭据，且不发起
  大规模真实下载）；详见 `docs/rdh2/acceptance.md`。

### 详细记录 · 第二轮（盲测反馈）

#### Added

- **极简 AI 服务配置**：7 家厂商预置（地址经无凭据 `/models` 探测核实），
  模型列表运行时拉取，不写死模型 ID；保留折叠的高级参数。
- **RDH Local API Key**：`rdh app init` 自动生成 0600 密钥；`/api/*`、`/ws/*` 默认校验，
  同源网页放行，外部 Agent 用 `X-RDH-Key`；新增 `rdh app key|rotate-key`。
- **预置数据源卡片**：NCAR / CDS / GEE 的配置状态、认证方式、下一步与真实连通性探测；
  GEE 如实标 `NOT_IMPLEMENTED`。
- **代理设置**：读取环境变量与 macOS 系统代理、手动配置、真实链路测试；不改系统配置。
- **Chat + 本地工具**：OpenAI / Anthropic 双协议原生工具调用与 **SSE 流式输出**；
  DeepSeek 风格对话页（会话历史、Markdown、工具卡片、计划卡片）；12 个本地工具
  （数据源、存储、Provider、下载任务/快照、计划列表、环境诊断、路径校验、网络测试）。
- **Agent 审批动作**：模型可提议 `dispatch_download` / `set_default_provider` / `set_proxy`，
  界面生成一次性审批卡片，用户确认后由 `POST /api/approvals/{id}/confirm` 执行。
- **计划一键派发**：对话里的计划卡片按「本地校验 → 人工确认 → 创建作业」顺序执行，
  校验不通过不会开始下载。
- **按源并发限流**：`claim_tasks(per_source_limit=...)` 在写事务内执行，
  同一数据源在途任务不超过配置值。
- **部署文档**：`docs/AGENT_DEPLOYMENT.md`、`docs/AGENT_FIRST_INSTALL_PROMPT.md`、
  `docs/rdh2/round2-status.md`。

#### Changed

- 路线选择改为 **资格 → 能力 → 来源优先级（NCAR > GEE > CDS）**；不合格的 NCAR
  不会压过合格的 CDS。
- 「AI Provider」页改名为「AI 服务」并重做为厂商卡片流程；「网络测速」入口改名「高级诊断」。

#### Notes
- GEE 接入、HTTP `/mcp`、原生目录选择器、代理注入传输、动态并发、流式输出仍为
  `NOT_IMPLEMENTED`，见 `docs/rdh2/round2-status.md`。

## [1.2.1] — 2026-11-27

### Added

- **Route Intelligence**：新增 `routing/`，把 dataset/source/transport/adapter 状态拆成
  五态能力矩阵，支持候选 route discovery、低字节量 probe、benchmark 经验、qualification、
  可解释选择与下载 policy。
- **Route Experience Registry**：原子 JSON 持久化 route 历史与 qualification；过期 route
  必须重新 probe，连续失败降级。
- **`rdh route plan|evaluate|select|qualify`**：CLI-first 的 route discovery 与 selection 入口。
- **ERA5 route-planning fixture**：覆盖 37 pressure levels、5 variables、CDS/NCAR 多 route、
  Case A–F 偷懒回归、未实现 adapter 与过期 route 场景。

### Changed

- MCP `estimate_acquisition` / `create_execution_plan` 返回 route plan/evaluation/needs_probe；
  有 qualified selected route 时，规划只使用该 route 的 source adapter。
- CDS 仍只是普通 source route；没有硬编码 source 优先级。

### Fixed

- **RDH-001**：报告与交付清单改为按所选 plan 的 task/asset 快照取数据源，不再读取会被
  历史记录污染的全局 `sources` 表；`report generate` 默认选择最新计划。
- **RDH-002**：NCAR 适配器支持 `filelist/{year}{gindex}` 与可选 THREDDS NCSS 原生发现，
  包含变量/文件名显式映射、区域/时段子集、单响应大小上限和发现后免二次 HEAD。
- **RDH-003**：交付 ID 改为 request/plan/证据内容派生的确定性 ID；相同证据重复生成命中
  同一交付文件。
- **RDH-HTTP-01**：HTTP 连接池大小、keepalive 与 pool timeout 改为正式配置项。
- **RDH-HEARTBEAT-01**：恢复流程不再替未知 owner 续租；心跳尚新的孤儿 RUNNING 保持不动，
  心跳过期后才回收，避免永久续命。
- **RDH-CLI-02**：`task run <plan>` 的 claim 与 unfinished 计数均按 plan 过滤，不再扫描
  同库其它计划。
- **RDH-REPORT-FILEID / RDH-TIME-OVERFLOW**：报告按 file_id 过滤并去重完整性证据；
  NetCDF 时间填充值溢出返回未知时间而不是打死完整性线程。

### Known gaps

- 真实 source-specific capability probe 与 benchmark 仍需按平台实现；默认健康探针不会伪造
  科学能力或速度。
- Route Intelligence 已提供 policy/materialize 接口，但默认 `download()` 仍要求组合根注入
  现有 scheduler/transport executor，不能绕过执行层直接调用平台 SDK。

## [1.1.0] — 2026-11-06

### v1.1.0 增补（真实链路效率基准）

- **新增** `scripts/chain_speed_bench.py`：80% 响应率停止规则的全链路测速基准，
  支持 `local` / `ncar` / `earthdata` / `gee` / `cds` / `copernicus` 模式，
  每条路径输出响应率、中位/P95 耗时、吞吐与逐样本原始记录。
- **新增** [`docs/chain-speed-benchmark.md`](docs/chain-speed-benchmark.md)：三条链路实测对比报告
  （Earthdata / GEE / NCAR），含方法、口径与未测项登记。
- **新增** `redact_url()`：日志/事件写入前对签名类查询参数（`Signature`/`X-Amz-Credential`/
  `token` 等）脱敏并截断，修复**凭据泄露到 `transfer_logs`** 的安全问题（7 个安全用例）。
- **新增** `HttpTransportAdapter(extra_headers=...)`：支持需要 Bearer token 的科研数据源
  （修复 RDH 无法下载任何受保护资源）。

### v1.1.0 实测结果（2026-11-06）

| 链路 | baseline 响应率 | RDH 响应率 | baseline 中位 | RDH 中位 |
|---|---:|---:|---:|---:|
| Earthdata（0.17 MB 受保护） | 100% | **100%** | 3.50 s | 6.04 s |
| GEE（云端 Export→Drive） | 100% | **100%** | 46.56 s | 48.28 s |
| NCAR GDEX（58.3 MB） | **88%** | **100%** | 15.75 s | **14.18 s** |

**核心结论**：本项目不使网络变快；它使**下载失败可恢复**（NCAR 88%→100%）、
**成功数据经过验证**、**固定成本随文件增大被摊薄**。小文件上 RDH 比朴素脚本慢 1.7×（校验/交付成本），
GEE 上仅慢 3.7%（瓶颈是云端排队）。



本轮主题：**从"CLI 数据采集框架"升级为"Agent-native 数据获取基础设施"**。
在保留既有执行层（979 个测试、真实实测记录）的前提下，补齐 Agent 接入层与契约层。

### 新增

- **MCP Server（M5）**：18 个 MCP Tool（`search_datasets` / `inspect_dataset` /
  `compare_datasets` / `get_provider_capabilities` / `check_environment` /
  `get_environment_requirements` / `validate_environment` / `validate_request` /
  `estimate_acquisition` / `create_execution_plan` / `get_execution_plan` /
  `submit_acquisition` / `get_task_status` / `cancel_task` / `list_workers` /
  `get_route_status` / `verify_dataset` / `get_manifest`）；统一响应信封；
  19 个结构化错误码。`pip install -e ".[mcp]"` + `rdh-mcp` 入口。
- **副作用授权（ADR-0011）**：`submit_acquisition` 必须携带 `create_execution_plan`
  签发的 HMAC 令牌（一次性 `jti`、有期限、绑定计划指纹）；密钥 `~/.rdh/approval.key`
  权限 0600、`O_EXCL` 原子生成；防重放与重复提交幂等返回。
- **Agent Skills × 4（M6）**：`data-discovery` / `environment-setup` /
  `data-acquisition` / `data-validation`；跨 Codex 与 Claude Code 复用；
  `scripts/install_skills.{sh,ps1}`（幂等、`--dry-run`、`--uninstall`）。
- **环境配置系统（M2）**：5 个 Provider 的真实要求声明、`find_spec` 依赖探针、
  三种凭据引用（`env:` / `file:` / `keyring:`，**只返回 present 布尔**）、
  只读网络探测、磁盘检查、组合校验器；secret 不泄露有 7 个 sentinel 专项用例。
- **多节点与多链路（M4）**：Worker Contract + SQLite Registry（注册/心跳/健康判定）、
  Local Worker、**真实 Remote Worker 协议**（7 端点，含 Range 回传与幂等）、
  Route Contract + RouteManager（**只凭实测性能打分**）、故障转移与重试。
- **Provider 契约 v1（M3）**：`providers/` 层（数据集目录与能力声明），
  NASA Earthdata（CMR + EDL）、Copernicus Data Space（STAC/OData + OAuth2）。
- **需求级状态机（ADR-0007）**：`core/acquisition.py`，17 态 + 5 个异常态，
  与既有 12 态传输任务状态机**并列不合并**；289 组合穷举测试。
- **版本化请求契约 v1.2（ADR-0012）**：`schema_version` 守卫；坐标顺序固定
  `[W,S,E,N]`（CDS 的 `[N,W,S,E]` 转序集中在 `to_cds_area` 并强制测试）；日期闭开区间；
  仅 UTC；频率枚举；语义变量名 → 平台原生 ID 的显式映射槽；接入 MCP `request` 参数。
- **交付到用户路径（ADR-0015）**：`delivery/` 包，把权威副本交付到用户指定的
  `./data/raw`；默认**不覆盖**，冲突返回 `overwrite`/`skip`/`suffix`；原子写入
  （copy → fsync → 同目录 rename）。

### 修复（都是审计/端到端测试中发现的真实缺陷）

- **交付路径缺失**：原实现只把数据放到 `~/.rdh/raw/`，用户要求的 `./data/raw`
  **从未被使用**。新增 `delivery` 包修正。
- **审批闸门可绕过**：需求级状态机的 `PAUSED → QUEUED` 曾能跳过 `AWAITING_APPROVAL`
  直接入队。已移除该边并加断言。
- **科学校验从未生效**：`variable_present` / `time_coverage` 因调用方不传期望值
  而被永远判 `SKIPPED`。已改为从**请求契约**派生期望值；`time_coverage` 本轮真正实现
  （解码 NetCDF 时间轴），不再是"未实现"。
- **语义名与原生名未桥接**：请求声明 `temperature` 而文件里是 `t` 时永远失败。
  已实现 `native_names` 映射并贯通到 worker 与完整性检查。
- **CDS 签名结果 URL 被改写**：规划器把已完成 submit→poll→results 的资产改写成
  `cds://` 模板，导致传输层拿不到可下载地址、任务必然失败。已改为保留真实结果 URL。
- **MCP 层 3 个只在真实子进程往返时暴露的 bug**：SDK 自行重定向 fd 导致协议帧写进
  stderr；`fingerprint()` 对 JSON 键序敏感导致刚签发的令牌失效；幂等判断位置错误
  导致重复提交被误报。

### 实测与验证边界

- **全量测试**：`1728 passed, 30 deselected, rc=0`（上一版 979）；`ruff check` 全绿；
  `mypy --strict` 128 源文件 0 错误。
- **M7 端到端场景 A–F**：`tests/integration/test_m7_scenarios.py` 10 个测试通过
  （ERA5 全链路 / NCAR 全链路 / 缺凭据引导 / 节点失败 / 中断续传 / 目标已存在）。
- **CDS 真实取数本轮未重测**：按用户明确指令不做 cdsapi 抓取测试（ADR-0014）；
  上次实测 2026-11-04，见 `benchmarks/m6/`。
- **NASA Earthdata / Copernicus Dataspace 真实下载 `UNVERIFIED`**（需各自账户）。
- **GEE 未实现**：本机对 Google 认证域不可达，且需 Cloud 项目资格验证。
- **真实公网远程 Worker 节点 `NOT_RUN`**（本机环回的远程协议已真实验证）。
- **在真实 Codex / Claude Code 会话中的端到端验证 `NOT_RUN`**（需用户本地安装）。

### 文档

- 新增 [`docs/roadmap.md`](docs/roadmap.md)（里程碑真实状态 + 阻塞原因）、
  [`docs/repository-audit.md`](docs/repository-audit.md)（M0 审计）、
  [`docs/decisions/`](docs/decisions/)（9 份 ADR）、[`docs/mcp.md`](docs/mcp.md)、
  [`docs/skills.md`](docs/skills.md)、[`docs/workers.md`](docs/workers.md)、
  [`docs/environment-setup.md`](docs/environment-setup.md)、`docs/research/`（3 份调研）。
- README 按真实能力重写（Agent-native 定位 + 逐项标注已验证/未验证/未实现）。

---

## [0.1.0] — 2026-11-04

首个公开版本：M0–M5 完整采集链路 + M6 轻量效率基准（真实 ERA5）。

### 新增

- **工程骨架（M0）**：10 个 Pydantic v2 持久化模型（全 `frozen` + `extra=forbid`）、
  12 态任务状态机（30 条合法边）、8 个 `@runtime_checkable` Protocol、模块依赖矩阵、
  YAML 严格配置（`env:` 展开、错误定位到 `文件:行`）、Typer CLI 骨架。
- **SQLite Manifest（M1）**：版本化迁移、仓库层（任务/目录/文件/校验/交付）、
  租约 + 心跳、单写者语义、`rdh db init/status/migrate`。
- **传输引擎（M2）**：httpx 流式下载（`.part` + `os.replace` 原子提交）、
  断点续传三重自证（大小 + 校验器 + 来源身份）、按状态码分类的有限重试、
  有界并发、取消；boto3 S3（ETag 不当 MD5）。
- **数据源适配（M3）**：Copernicus CDS（真实 retrieve/v1 schema、参数翻译、异步
  submit→poll→results 生命周期）、NSF NCAR GDEX/RDA（公开目录 API、文件发现）、
  Source Registry（工厂注册，无按源 `if/else`）。
- **计划与调度（M4）**：YAML 需求（分段 + 扁平格式）、源匹配与任务拆分、确定性
  `plan_id`/`task_id`、原子领取、租约 + 心跳、崩溃恢复与对账、暂停/恢复/重试/取消。
- **完整性与存储（M5）**：六层校验链（存在性/大小/SHA-256/协议/格式/科学）、
  staging→raw 原子提交、quarantine 隔离、交付清单与采集报告（JSON 导出）。
- **CDS 传输适配器**：`CdsApiTransport` 接管 `cds_api` 路由（签名 URL 下载、
  过期 403 不可重试），复用 HTTP 适配器的流式/续传/重试语义。
- **M6 轻量下载效率基准**：`scripts/m6_efficiency_bench.py`（三种获取条件、
  分阶段计时、产物 xarray 校验）、报告与验收记录。
- **工程设施**：GitHub Actions CI（Ubuntu + macOS，Python 3.12/3.13：lint、
  mypy strict、离线测试、覆盖率）、tag 触发的 Release 构建工作流。

### 实测数据（M6，2026-11-04）

- 纯 NCAR GDEX：端到端 **113.6 s**，下载 1 134 576 716 B，下载段 10.5 MB/s（无排队）。
- 纯 CDS API：3 天逐时请求在 CDS 拥塞期 **45 min 未就绪**（数据集级队列）；
  降量到 2°×2°×1 时次（25 116 B）后 **30.2 s** 完成（生成 28.71 s + 下载 1.49 s），
  相对拥塞期 **≥89×** 改善。
- 混合制（双源同时投递）：先就绪 **112.55 s**（NCAR 胜出），CDS 侧 45 min 未就绪；
  建议改为"串行 CDS + 超时转 NCAR"（CDS 现行政策要求串行提交）。

### 质量门

- 离线测试 **979 passed / 14 network deselected / 0 failed**（network 用例默认不跑）。
- 覆盖率 **85%**；`ruff check`、`ruff format --check` 全绿；`mypy --strict` 无问题。

### 已知限制与未验证（NOT RUN ≠ PASS）

- 调度器内真实 CDS 端到端（需 CDS 许可 + 排队；传输层已实现并有单测）。
- S3 端到端（无 MinIO/S3 环境）；S3 multipart 并行下载未实现。
- 长时间稳定性（数小时连续采集）、大文件 RSS 曲线未测。
- 多进程同时写同一 Manifest 不支持（单写者设计）。
- Globus / Zarr 访问路径未实现（不虚构桶名/前缀规则）。

[0.1.0]: https://github.com/Neiyako/ResearchDataHub/releases/tag/v0.1.0
