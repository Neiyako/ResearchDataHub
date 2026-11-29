# 第三轮测试与验证记录

> 结论标签：`PASS` / `CONDITIONAL_PASS` / `FAIL` / `INSUFFICIENT_EVIDENCE` / `NOT_RUN`。
> `NOT_RUN` 不等于通过。本文件只记录**实际执行过**的命令与观察。

---

## 1. 自动化测试

复跑命令：

```bash
.venv/bin/python -m pytest --timeout=300
.venv/bin/ruff check src tests
.venv/bin/mypy src/researchdatahub
cd frontend && npx vue-tsc --noEmit && npm run build
```

全量结果（代码冻结后，2026-11-29）：

```
1950 passed, 30 deselected, 1 warning in 192.56s   # exit 0
```

`30 deselected` 是 pyproject 里默认排除的 `network` 标记（真实外网用例），
需要凭据与用户授权，本轮未启用。

### 1.1 本轮新增用例（48 个）

| 文件 | 数量 | 覆盖 |
|---|---|---|
| `tests/unit/test_scheduler/test_source_isolation.py` | 6 | 单源失败/暂停/熔断/指标独立、退避续跑、存储根落点 |
| `tests/unit/test_api/test_task_view.py` | 7 | 标题生成、跨版本分组、状态派生、归档过滤、详情、路由、清理安全 |
| `tests/unit/test_storage/test_settings.py` | 14 | 7 种路径状态、优先级解析、0600 持久化、损坏回退、浏览、创建、预览 |
| `tests/unit/test_integrity/test_revalidation.py` | 7 | 重新验证通过/截断/文件缺失、追加不删历史、重试派生新任务、ID 唯一 |
| `tests/unit/test_manifest/test_migration_v4.py` | 3 | v3 → v4 升级不丢数据、新列/新表存在、归档与按源状态往返 |
| `tests/unit/test_api/test_third_round_contract.py` | 11 | 存储设置/探测/浏览/创建、源状态与启停、工具白名单、审批确认、目录显示（缺失路径不崩） |

### 1.2 关键场景用什么验证

| 需求条款 | 验证方式 | 结论 |
|---|---|---|
| §3.4 单源故障不影响其它源 | 真实本地 HTTP 服务器：CDS 恒 500，NCAR 正常 → NCAR 任务 COMPLETED、CDS FAILED | PASS |
| §3.4 单源暂停 | `source_runtime.paused` 后 CDS 任务保持 QUEUED，NCAR 完成 | PASS |
| §3.4 熔断只停自己 | 阈值=1，CDS 失败一次后第二个 CDS 任务保持 QUEUED，`registry.state("cds").health == "OPEN"` 而 ncar 为 HEALTHY | PASS |
| §3.4 独立指标 | 两个源的 `completed` / `bytes_transferred` 分别计数 | PASS |
| §2.2 自动验证 | 沿用既有 `TaskExecutor` 链路（既有测试覆盖）；本轮补"重新验证"与"重试派生" | PASS |
| §2.6 状态一致 | `COMPLETED_WITH_ISSUES` 不折叠成 `COMPLETED` | PASS |
| §4.4 路径状态 | 空/相对/不存在/只读/空间不足分别断言 | PASS |
| §4.6 优先级 | 任务覆盖 > 项目 > 全局 > 配置默认 | PASS |
| §4.7 改全局不搬数据 | 已确认计划使用快照路径（代码路径 + 迁移测试） | PASS |
| §7 旧库迁移 | 用只含 v1–v3 的迁移表建库 → 升级 v4 → 任务仍在 | PASS |
| §5.3 工具接入 | 26 个工具名断言 + 未知工具返回结构化失败 + `propose_action` 审批执行 | PASS |

### 1.3 未运行 / 无法自动化的部分

| 项 | 状态 | 原因 |
|---|---|---|
| 真实 AI Provider 端到端（含工具调用） | **NOT_RUN** | 无第三方凭据；第二轮已用假客户端覆盖契约 |
| 真实 NCAR / CDS 取数 | **NOT_RUN** | 需要真实凭据与许可；且不允许用大规模下载做架构测试 |
| GEE 适配器 | **NOT_IMPLEMENTED** | 沿用第二轮状态，本轮未改 |
| Windows / Linux 实机 | **NOT_RUN** | 仅在 macOS 验证 |
| 浏览器内完整"AI → 计划 → 下载 → 验证"闭环 | **NOT_RUN**（自动化）| 需要 AI 凭据；界面层用**真实后端 + 预置真实记录**手工验证（见 §2） |

---

## 2. 手工验证（真实后端 + 真实浏览器）

启动：`rdh-api --port 8798 --root /tmp/rdh-preview`（`frontend/dist` 由后端托管）。

| 步骤 | 观察 | 结论 |
|---|---|---|
| 打开 `/downloads` | 五项导航；「实时连接」；空态提示 | PASS |
| 写入一条真实完成记录（真实文件 + FileRecord + IntegrityReport）后刷新 | 卡片标题 `ERA5 · clwc · 2010–2011`，状态「下载完成」，`文件 1 / 1`，`完整性验证通过（1）` | PASS |
| 点「查看详情」 | 结论、需求、计划、存储根、文件（含校验状态）、底层任务默认折叠 | PASS |
| `/settings/storage` 输入相对路径 → 检查路径 | 提示「路径非法 / 请填写绝对路径」 | PASS |
| 输入 `/tmp/rdh-preview/smoke-data` → 检查路径 → 创建目录 | 先「目录不存在（确认时会创建）」，创建后「目录已创建」 | PASS |
| 保存为默认位置 | 「已保存」，数据位置变为该目录，**应用状态根不变** | PASS |
| 目录占用面板 | 改为显示新数据根下的 raw/staging/… | PASS |
| `/sources` 运行状态表 → 暂停 ncar | 该源显示「已暂停」，按钮变「恢复」，其它源不受影响；恢复后回到未运行 | PASS |
| `/settings/network` | 系统代理读取、直连/生效值与说明 | PASS |
| `/assistant` | 新增诊断类示例问题 | PASS |
| 卡片「移除记录」 | 卡片从列表消失并提示可恢复；勾选「含已移除」后重新出现 | PASS |
| 卡片「恢复记录」 | 提示「已恢复到下载中心」，卡片恢复为正常状态 | PASS |
| 卡片「重新验证」 | 真实重跑完整性链，提示「全部 1 个文件通过完整性验证。」 | PASS |
| 详情页按钮组 | 重新验证 / 打开存储目录 / 移除记录 / 清理文件 均渲染 | PASS |
| 「打开存储目录」 | 缺失路径返回结构化失败（已测）；**真实点击会在桌面弹出文件管理器窗口，自动化中未触发** | CONDITIONAL_PASS |

> 结论：界面层 **PASS**（真实 API、真实文件系统、真实数据库；没有静态假数据）。

---

## 3. 静态检查

| 命令 | 结果 |
|---|---|
| `ruff check src tests` | All checks passed |
| `mypy src/researchdatahub` | Success: no issues found in 179 source files |
| `vue-tsc --noEmit`（构建前置） | 通过 |
| `npm run build` | 通过（产出 `frontend/dist`） |

---

## 4. 已知限制

1. 熔断状态只在进程内；重启后重新观察（暂停状态是持久化的）。
2. `source_runtime.health` 目前只写 `UNKNOWN` / `HEALTHY`（由暂停与恢复动作写入），
   运行中的实时健康来自进程内注册表。
3. 清理文件的路径白名单限定在「计划存储根 / 用户数据根 / 应用状态根」三者内；
   迁移过的数据若落在其它卷，需要先把该卷设为数据根再清理。
4. 目录浏览列出的是**后端进程**能看到的本机目录（本地应用，与文件选择器的语义一致）。
