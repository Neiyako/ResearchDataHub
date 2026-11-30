# DBAS 集成审计：RDH 与 HydroWeave-DBAS 的真实交接面

> 审计时间：2026-11-29
> DBAS 仓库：`/Users/apple/Desktop/era5数据dbas`，origin `https://github.com/Neiyako/HydroWeave-DBAS.git`
> 审计前提交：`bf18b4d fix(fetch): pass explicit RDH sources`
> 标签：`PASS` / `CONDITIONAL_PASS` / `FAIL` / `INSUFFICIENT_EVIDENCE` / `NOT_RUN`

---

## 1. 审计结论

| 问题 | 结论 | 证据 |
|---|---|---|
| DBAS 是否有 HTTP API | **没有** | `src/dbas/cli.py` 为 argparse CLI；无 FastAPI/Flask 服务 |
| DBAS 是否已有 RDH 对接 | **有**，但方向是「DBAS 主动拉取」 | `src/dbas/fetch/rdh.py` 调 RDH CLI，下载后复制并登记 |
| 最小侵入接缝 | **DBAS 正式 CLI + JSON 清单** | 新增 `dbas import rdh`，不直接写 catalog |
| 是否应复制全部数据 | **不应默认复制** | DBAS catalog 以 `volume_id + rel_path` 为身份，可引用原文件 |
| 是否可做可视化 | **没有 Web UI** | DBAS 是 CLI + SQLite + 报告/Zarr 层；可视化入口为 `dbas dataset show` 与后续分析工具 |

**一句话**：RDH 负责「取到并验证」，DBAS 负责「登记与管理」；接缝放在清单文件和 DBAS
官方 CLI，而不是共享数据库表。

---

## 2. RDH 侧事实（改造前）

| 能力 | 位置 | 状态 |
|---|---|---|
| 下载/校验 | `scheduler/worker.py`、`integrity/checker.py` | 已有，自动验证 |
| 交付清单 | `manifest/repository.py::build_delivery_manifest` | 已有，面向 RDH 内部交付 |
| 用户级任务视图 | `api/task_view.py` | 第三轮新增，含文件/校验/计划 |
| DBAS 配置/客户端 | 无 | **缺口** |
| 交接状态持久化 | 无 | **缺口** |
| 自动/手动导入 | 无 | **缺口** |

## 3. DBAS 侧事实（改造前）

| 能力 | 位置 | 说明 |
|---|---|---|
| catalog | `src/dbas_core/catalog/db.py`、`repository.py` | SQLite：volumes/files/variables/dimensions/datasets/quality_reports/tasks |
| 扫描与元数据 | `src/dbas/scanner/scan.py` | 文件盘点、NetCDF header 解析、校验和 |
| 卷管理 | `src/dbas/storage/volumes.py` | macOS `diskutil` 识别卷 UUID |
| RDH 拉取 | `src/dbas/fetch/rdh.py` | 调 RDH CLI → 复制到 `data/downloads` → 登记；**会复制文件** |
| 数据集查询 | CLI `dataset list/assign` | 没有 `dataset show`，无法直接展示变量/维度 |
| 数据集元数据列 | migration v2 | `datasets` 只有 id/label/description/source |

**关键风险**：原有 `fetch/rdh.py` 的方向是 DBAS 主动跑完整 RDH 下载链并复制文件。
这与「RDH 下载完成后交接给 DBAS」相反，也会产生第二份数据副本。本轮保留该路径不动，
新增**反向交接**：RDH 生成清单 → DBAS 导入，默认引用不复制。

---

## 4. 采用的集成方式

```
RDH（下载+校验+清单）
  └─ POST /api/integrations/dbas/send/{view_id}
       ├─ 生成 RDH Dataset Export Manifest v1（只读、无凭据）
       ├─ 写 <data_root>/deliveries/rdh-export/<manifest_id>.json（原子写）
       ├─ 记录 dbas_imports（IMPORT_REQUESTED）
       └─ 子进程：<dbas_python> -m dbas import rdh <manifest> --json ...
              └─ DBAS 校验清单 → 登记 volume/dataset/files → 解析 NetCDF header
                 → 写 dataset_manifests / dataset_integrity → 返回单行 JSON
```

### 4.1 为什么不是直接写 DBAS SQLite

- 会绕过 DBAS 的迁移、去重、文件身份（`volume_id + rel_path`）、元数据解析与任务入队。
- RDH 无法保证与 DBAS 的 schema 版本同步。
- 清单 + CLI 是可版本化、可重放、可人工检查的正式接口。

### 4.2 为什么不默认复制

- DBAS 的文件身份就是「卷 + 相对路径」，引用模式天然支持。
- TB 级数据复制代价高，且会产生两个事实源。
- 复制模式仍保留（`--mode copy`），由用户显式选择；复制后重算 SHA-256 必须与清单一致。

### 4.3 清单契约

Schema：`docs/schema/rdh-dataset-export-v1.schema.json`
结构：`dataset`（身份/变量/时间/空间/垂直层/单位/网格）、`files`（相对路径/SHA-256/
验证状态）、`provenance`（RDH 计划/请求/数据源/软件版本/配置快照）、
`integrity`（期望/实际/通过/失败/总字节/结论）、`import`（模式/建议卷/建议数据集）。

幂等键：`sha256(规范化数据集身份 + 文件相对路径/大小/校验值)`；
`manifest_id = rdh-manifest-<前 16 位>`。同一份数据重复导出得到同一 ID。

---

## 5. DBAS 侧新增能力（最小侵入）

| 变更 | 文件 | 说明 |
|---|---|---|
| 清单导入器 | `src/dbas/importers/rdh_manifest.py` | stdlib 结构校验、路径逃逸拒绝、reference/copy、逐文件校验、幂等 |
| schema v3 | `src/dbas_core/catalog/db.py` | `dataset_manifests`、`dataset_integrity`、`datasets.metadata_json` |
| CLI | `src/dbas/cli.py` | `dbas import rdh`、`dbas dataset show` |
| 数据集详情 | `src/dbas_core/catalog/repository.py::describe_dataset` | 文件/变量/维度/时间/空间/来源清单 |
| 文档 | `docs/rdh-handoff.md` | 命令、模式、幂等、失败恢复、边界 |
| 测试 | `tests/test_rdh_manifest_import.py` | 23 项（新增 22 + dataset show） |

**没有**重写 catalog、扫描器、元数据解析或任务队列。

---

## 6. 交接状态机（两端分开）

RDH `dbas_imports.state`：

```
EXPORT_READY → IMPORT_REQUESTED → IMPORTING → IMPORT_VALIDATING → REGISTERED
                                      │
                                      ├─ IMPORT_FAILED（可重试）
                                      └─ NEEDS_ATTENTION（DBAS 明确判定不合格）
```

- 下载完成 ≠ 导入成功；导入成功 ≠ 科学质量通过。
- DBAS 不可用：请求留在 `IMPORT_REQUESTED`，下载任务不受影响。
- 同一 `manifest_id` 只保留一条记录；已 `REGISTERED` 的重复提交不再调用 DBAS。

---

## 7. 实际验证

### 7.1 自动化（PASS）

| 用例 | 覆盖 |
|---|---|
| `tests/unit/test_integrations/test_manifest.py`（7） | 确定性幂等、未验证拒绝、强制诊断、文件缺失、路径逃逸、无凭据、原子写 |
| `tests/unit/test_integrations/test_handoff_service.py`（8） | 离线排队、登记、幂等、validation_failed、重试 no-op、恢复同步、清单缺失、导出不联系 DBAS |
| `tests/integration/test_rdh_dbas_e2e.py`（1） | 真实本地 HTTP 下载 → 校验 → 清单 → 隔离 DBAS 导入 → 文件/变量/维度/时间/幂等/不复制 |
| DBAS `tests/test_rdh_manifest_import.py`（23） | 导入器 + CLI + v2→v3 迁移 + `dataset show` |

E2E 结果：`status=imported`、`files_verified=1`、`metadata_parsed>=1`；
DBAS catalog 中 `clwc/ciwc/crwc/cswc` 与 `time/level/latitude/longitude` 均可查询；
重复导入返回 `already_imported`，文件与清单行数不变；DBAS 项目根下没有 `.nc` 副本。

### 7.2 浏览器（PASS）

在隔离 DBAS 项目 `/private/tmp/rdh-ui-dbas` 上，从 RDH 任务详情点击「发送到 DBAS」：

- 页面显示：`已登记 · Dataset era5_cloud_water · 文件 1/1 验证通过`
- `dbas dataset show era5_cloud_water --json` 返回：
  `variables=[ciwc, clwc, crwc, cswc, latitude, level, longitude, time]`，
  `dimensions=[latitude, level, longitude, time]`，
  时间 `2010-05-01T00:00:00 → 2010-05-01T01:00:00`，`manifest_id=rdh-manifest-...`

数据是**合成 NetCDF**（变量名与 ERA5 云水案例同形），不是真实 ERA5 科研数据。

### 7.3 未验证

| 项 | 状态 | 原因 |
|---|---|---|
| 真实 ERA5 clwc/ciwc/crwc/cswc（2010/2012/2015，37 层，小时级） | **NOT_RUN** | 需要 CDS 凭据与下载许可；不得用代理数据冒充 |
| DBAS Web 可视化 / EDA 完整流程 | **NOT_RUN** | DBAS 没有 Web UI；本轮提供 `dataset show` 与既有分析/Zarr 能力 |
| 文件移动/断盘后的引用失效处理 | **CONDITIONAL_PASS** | 导入时逐文件存在性与 SHA-256 校验；导入后外部移动未做自动监控 |
| copy 模式大文件性能 | **NOT_RUN** | 仅用小文件验证原子复制与幂等 |

---

## 8. 关键文件

RDH：
- `src/researchdatahub/integrations/manifest.py`
- `src/researchdatahub/integrations/dbas.py`
- `src/researchdatahub/integrations/service.py`
- `src/researchdatahub/api/routes_integrations.py`
- `src/researchdatahub/manifest/schema.py`（v5：`dbas_imports`）
- `frontend/src/views/TaskDetailView.vue`
- `frontend/src/views/SettingsView.vue`

DBAS：
- `src/dbas/importers/rdh_manifest.py`
- `src/dbas/cli.py`
- `src/dbas_core/catalog/db.py`
- `src/dbas_core/catalog/repository.py`
- `tests/test_rdh_manifest_import.py`
- `docs/rdh-handoff.md`
