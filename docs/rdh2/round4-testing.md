# 第四轮测试与验证记录

> 结论标签：`PASS` / `CONDITIONAL_PASS` / `FAIL` / `INSUFFICIENT_EVIDENCE` / `NOT_RUN`
> 只记录实际执行过的命令与观察；`NOT_RUN` 不等于通过。

---

## 1. 命令与结果

| 命令 | 结果 |
|---|---|
| `.venv/bin/python -m pytest -q --timeout=300`（RDH） | exit `0`；收集 1992 项，全绿 |
| `.venv/bin/ruff check src tests`（RDH） | `All checks passed!` |
| `.venv/bin/mypy src/researchdatahub`（RDH） | `Success: no issues found in 189 source files` |
| `cd frontend && npx vue-tsc --noEmit` | 通过 |
| `cd frontend && npm run build` | 通过（Vite 构建成功） |
| DBAS `.venv/bin/python -m pytest -q` | exit `0`；收集 201 项，全绿 |
| DBAS `.venv/bin/ruff check src tests` | `All checks passed!` |
| DBAS `.venv/bin/mypy src` | `Success: no issues found in 43 source files` |

运行目录：RDH 必须在仓库根（测试依赖 `configs/defaults.yaml` 相对路径）。

---

## 2. 本轮新增用例

| 文件 | 数量 | 覆盖 |
|---|---|---|
| `tests/unit/test_progress/test_events.py` | 7 | 序号/ID、回放/缺口、队列替换、live、日志持久化 |
| `tests/unit/test_progress/test_recorder.py` | 4 | 250 ms 节流、速度/ETA、续传基线、终态清理 |
| `tests/unit/test_scheduler/test_realtime_pipeline.py` | 2 | 真实 HTTP 慢速下载的事件顺序、单调字节、速度/ETA |
| `tests/unit/test_storage/test_disks.py` | 5 | 真实枚举、容量、越界/符号链接、创建、探测 |
| `tests/unit/test_integrations/test_manifest.py` | 7 | 幂等、未验证拒绝、缺失文件、路径逃逸、无凭据、原子写 |
| `tests/unit/test_integrations/test_handoff_service.py` | 8 | 离线排队、登记、幂等、失败分类、重试、同步 |
| `tests/unit/test_api/test_integration_routes.py` | 5 | 路由注册、DBAS 设置、磁盘 API |
| `tests/unit/test_api/test_websocket.py` | +1 | `since` 回放顺序 |
| `tests/unit/test_api/test_task_view.py` | +1 | 无 `rdh.plan_id` 的原始计划仍聚合文件/验证 |
| `tests/unit/test_manifest/test_migration_v5.py` | 2 | v4→v5、事件/交接表 |
| `tests/integration/test_rdh_dbas_e2e.py` | 1 | 下载→校验→清单→DBAS→元数据→幂等→不复制 |

---

## 3. 关键场景与证据

| 需求 | 验证方式 | 结论 |
|---|---|---|
| 实时进度非轮询 | 真实本地 HTTP 慢速下载 → 事件总线；事件按 250 ms 采样 | PASS |
| 事件顺序/去重 | `sequence` 单调、`event_id` 唯一；WS `since` 回放 | PASS |
| 续传不污染速度 | 首回调 500 MB 基线 + 10 KB 增量，速度约 100 KB/s | PASS |
| WebSocket 断开不影响下载 | 后端设计 + 回放测试；浏览器断网未自动化 | CONDITIONAL_PASS |
| 磁盘枚举/容量 | macOS 真实卷；浏览器显示 460 GiB / 86 GiB 可用 | PASS |
| 目录越界 | `..` 与符号链接均拒绝 | PASS |
| DBAS 离线不影响下载 | 禁用/不可用 → `IMPORT_REQUESTED`，下载结果不变 | PASS |
| 清单 Schema | RDH 生成 + DBAS 结构校验；路径/校验值非法拒绝 | PASS |
| 重复导入 | `already_imported`；文件/清单行数不变 | PASS |
| 元数据可见 | DBAS `dataset show` 返回变量/维度/时间/空间 | PASS |
| 端到端 | `tests/integration/test_rdh_dbas_e2e.py` 真实执行 | PASS |

E2E 明细：本地 HTTP 下载合成 NetCDF → RDH `COMPLETED` + 完整性 `PASSED` →
清单 `PASSED` → DBAS `status=imported`、`files_verified=1`、`metadata_parsed>=1`；
catalog 中 `dataset_manifests`/`dataset_integrity`/`variables`/`dimensions` 均有记录；
DBAS 项目根下没有 `.nc` 副本（reference 模式）。

---

## 4. 浏览器验证（真实后端 + 浏览器）

启动隔离实例：`rdh-api --port 57483 --root /tmp/rdh-preview-ui`（`frontend/dist` 由后端托管）。

| 步骤 | 观察 | 结论 |
|---|---|---|
| 首页 | 五项导航、后端已连接、存储容量 | PASS |
| 设置 → 存储 → 选择磁盘和目录 | 真实卷列表（Macintosh HD / WorkBuddy / Antigravity / Recovery），容量条与状态 | PASS |
| 选择系统盘 → 目录阶段 | 默认 `~/ResearchData`；状态 `NOT_EXISTS`；剩余 86 GiB | PASS |
| 输入 `/tmp` → 检查 → 新建 `rdh-ui-test` | 创建成功、路径更新、状态「可用」 | PASS |
| 使用此目录 | 保存成功，当前数据位置变为该目录 | PASS |
| 设置 → DBAS 集成 | 填写真实 DBAS 项目与解释器 → 保存 → 测试连接 `PASS` | PASS |
| 下载中心（真实本地下载记录） | `文件 1/1`、`已下载 11.7 KiB / 11.7 KiB`、`完整性验证通过（1）` | PASS |
| 任务详情 → DBAS 数据交接 | 显示 DBAS 可连接、目标 Dataset、项目路径 | PASS |
| 点击「发送到 DBAS」 | `已登记 · Dataset era5_cloud_water · 文件 1/1 验证通过` | PASS |
| `dbas dataset show`（隔离项目） | 变量 `clwc/ciwc/crwc/cswc`、维度 `time/level/latitude/longitude`、时间范围 | PASS |
| 实时进度（模拟慢速本地源） | 20%→59%，3→9 MiB，1.4 MiB/s，ETA 9→4 s，worker/ncar 源速度同步 | PASS |

数据说明：浏览器验证使用**合成 NetCDF**（变量名与 ERA5 云水案例同形），
不是真实 ERA5 科研数据；DBAS 使用 `/private/tmp/rdh-ui-dbas` 隔离 catalog。

---

## 5. 未运行 / 不能报通过

| 项 | 状态 | 原因 |
|---|---|---|
| 真实 ERA5 clwc/ciwc/crwc/cswc（2010/2012/2015，37 层，小时级，25–40°N/70–105°E） | **NOT_RUN** | 需要 CDS 凭据/许可；不得用代理数据冒充 |
| 真实 NCAR/CDS 外网下载 | **NOT_RUN** | 同上；不使用大规模外网下载做架构测试 |
| Windows / Linux 实机（磁盘枚举、路径语义） | **NOT_RUN** | 仅在 macOS 验证 |
| 浏览器 WebSocket 断线重连 | **NOT_RUN**（界面） | 后端回放用例 PASS；未自动化断网 |
| 多浏览器/高负载 WS 压测 | **NOT_RUN** | 需要压测环境 |
| 真实 DBAS Web 可视化 / EDA | **NOT_RUN** | DBAS 无 Web UI；本轮提供 `dataset show` 与既有分析/Zarr 能力 |
| copy 模式大文件性能 | **NOT_RUN** | 仅小文件验证原子复制/幂等 |
| GEE 适配器 | **NOT_IMPLEMENTED** | 沿用既有状态 |

---

## 6. 复跑

```bash
cd /Users/apple/Desktop/ResearchDataHub
.venv/bin/python -m pytest -q --timeout=300
.venv/bin/ruff check src tests
.venv/bin/mypy src/researchdatahub
cd frontend && npx vue-tsc --noEmit && npm run build
```

DBAS：

```bash
cd /Users/apple/Desktop/era5数据dbas
.venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```
