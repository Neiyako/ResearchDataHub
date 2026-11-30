# RDH × DBAS 集成架构

> RDH：获取、组织、验证数据；DBAS：接收、登记、管理、检索、分析数据。
> 契约：`docs/schema/rdh-dataset-export-v1.schema.json`
> 审计：`docs/audit/DBAS_INTEGRATION_AUDIT.md`

---

## 1. 边界与原则

| RDH 负责 | DBAS 负责 |
|---|---|
| 需求 → 计划 → 下载 → 完整性验证 | 数据集登记 → 文件身份 → 元数据解析 → 检索/分析 |
| 生成只读导出清单 | 读取清单、校验文件、登记 catalog |
| 记录交接状态 | 记录导入清单与完整性记录 |
| 不直接写 DBAS 数据库 | 不重复实现下载/校验 |

- 两个系统状态**分开保存**；下载完成 ≠ 导入成功 ≠ 科学质量通过。
- 默认**引用路径**，不复制大文件。
- 所有跨系统动作写事件（`dbas.import.*`）与 `dbas_imports` 记录。

---

## 2. RDH 侧组件

| 组件 | 文件 | 作用 |
|---|---|---|
| 清单生成 | `integrations/manifest.py` | 从用户任务视图生成 v1 清单；确定性幂等；拒绝未验证文件与凭据字段 |
| DBAS 客户端 | `integrations/dbas.py` | 子进程调用 `dbas import rdh --json`；超时/非零退出/解析失败分类 |
| 交接服务 | `integrations/service.py` | 导出、提交、重试、同步、队列查询 |
| API | `api/routes_integrations.py` | `/api/integrations/dbas/*` |
| 持久化 | `manifest/schema.py` v5 | `dbas_imports` |
| UI | `TaskDetailView.vue`、`SettingsView.vue` | 任务详情交接区、DBAS 集成设置 |

### 2.1 Manifest 关键字段

- `dataset`：`dataset_id/name/type/source_provider/source_product/source_version/
  variables/temporal_range/spatial_extent/spatial_resolution/vertical_levels/
  coordinate_system/units/grid_definition/missing_value_definition/time_coordinate/
  processing_metadata`
- `files[]`：`file_id/relative_path/filename/format/size_bytes/checksum_algorithm/
  checksum/validation_status/variables/time_range/spatial_extent`
- `provenance`：`rdh_task_id/download_plan_id/request_id/source_route/
  download_timestamp/validation_timestamp/software_version/configuration_snapshot/
  source_metadata/data_root`
- `integrity`：期望/实际/通过/失败文件数、总字节、结论
- `import`：`mode(reference|copy)/suggested_volume_id/suggested_dataset_id/target_dir`

`relative_path` 相对 `provenance.data_root`；DBAS 可用 `--data-root` 覆盖。

---

## 3. 交接状态

```
EXPORT_READY
   │ 用户/自动发送
   ▼
IMPORT_REQUESTED ──(DBAS 不可用)──> 保持请求，等待重试
   │
   ▼
IMPORTING → IMPORT_VALIDATING → REGISTERED
                    │
                    ├─ IMPORT_FAILED（可重试）
                    └─ NEEDS_ATTENTION（需人工处理）
```

- 同一 `manifest_id` 唯一；重复导出/提交不产生第二条记录。
- `REGISTERED` 后重复提交直接返回，不再调用 DBAS。
- 自动导入：设置 `auto_import=true` 且任务视图状态 `COMPLETED`（全量验证通过）时触发；
  失败只记录，不影响下载结果。

---

## 4. DBAS 侧导入

`dbas import rdh <manifest> [--data-root] [--mode reference|copy]
[--volume-id] [--dataset-id] [--target-dir] [--allow-incomplete] [--json]`

流程：
1. 结构校验（schema、必填字段、路径逃逸、SHA-256 格式、files 非空）；
2. `integrity.status != PASSED` 默认拒绝；
3. 逐文件：存在性 → 大小 → SHA-256 → （copy 模式）原子复制后重算；
4. `register_volume` → `ensure_dataset` → `upsert_file` → `set_file_dataset` →
   `set_fingerprint`；
5. 同步解析 NetCDF header（变量/维度/时间/经纬度），失败不阻断；
6. 写 `dataset_manifests` 与 `dataset_integrity`；
7. 返回单行 JSON：`status/files_total/files_registered/files_verified/files_failed/
   metadata_parsed/warnings/errors/duration_ms`。

退出码：0 成功/已导入；2 数据校验失败；3 结构/参数错误。

### 4.1 去重与幂等

- 文件身份：`volume_id + rel_path`（DBAS 既有模型），重复导入不产生重复行。
- 清单身份：`manifest_id` 唯一；同 ID 不同摘要会被拒绝。
- 同名不同内容：copy 模式拒绝覆盖；reference 模式按清单相对路径登记，内容变化由
  SHA-256 校验暴露。

### 4.2 引用失效

引用模式不复制文件，因此原文件移动/断盘/删除会影响 DBAS。当前边界：
- 导入时逐文件校验，失败即 `validation_failed`，不登记为成功；
- 导入后外部变化不在本轮自动监控；DBAS 已有 `verify/checksum/scan` 与卷离线状态可用于复查；
- 需要强保证时使用 copy 模式。

---

## 5. 无 Web UI 的说明

DBAS 当前是 CLI + SQLite + Zarr/分析层，没有 Web 前端。因此：
- RDH 任务详情显示「已登记」并提供 `dbas dataset show <id>` 命令；
- `dbas dataset show --json` 返回文件、变量、维度、时间、空间、来源清单；
- 后续可视化/EDA 继续使用 DBAS 既有分析/Zarr 能力，不在本轮新建另一套 UI。

---

## 6. 验收证据

- 自动化：`tests/integration/test_rdh_dbas_e2e.py`（真实下载→校验→清单→DBAS→元数据→幂等）。
- 浏览器：任务详情点击「发送到 DBAS」→ `已登记 · Dataset era5_cloud_water · 文件 1/1`；
  `dbas dataset show` 返回 `clwc/ciwc/crwc/cswc` 与 `time/level/latitude/longitude`。
- 数据说明：合成 NetCDF，变量名与案例同形；真实 ERA5 云水数据 **NOT_RUN**（无凭据）。
