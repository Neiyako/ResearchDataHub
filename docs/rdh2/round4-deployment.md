# RDH 2.0 部署与首次数据交接

> 适用于本机单用户部署（macOS 已验证；Windows/Linux 未实机验证）。

---

## 1. 启动 RDH

```bash
cd /Users/apple/Desktop/ResearchDataHub
.venv/bin/python -m researchdatahub.api.app --port 8765 --root ~/.rdh
```

- `--root` 是**应用状态根**（manifest.db、日志、local_api_key、AI 配置）；
- 数据保存位置在界面「设置 → 存储」中选择，默认只影响新计划；
- 浏览器打开 `http://127.0.0.1:8765`。

外部程序调用 API 需要：

```bash
cat ~/.rdh/local_api_key
curl -H "X-RDH-Key: <key>" http://127.0.0.1:8765/api/health
```

前端开发模式：

```bash
cd frontend
npm install
npm run dev      # http://localhost:5173，/api 与 /ws 已代理
```

生产构建：`npm run build`，后端自动托管 `frontend/dist`。

---

## 2. 配置数据源

`configs/sources.yaml` 缺失 CDS 凭据时，应用仍可启动，但规划/执行接口返回
`sources_unavailable`。按 `docs/providers/` 配置凭据；不要在清单/日志中写凭据。

---

## 3. 选择磁盘与目录

1. 「设置 → 存储 → 选择磁盘和目录」；
2. 选择磁盘（容量、可用空间、文件系统、只读/可移动状态来自真实挂载卷）；
3. 选择/创建目录，或直接粘贴完整路径；
4. 检查状态（`VALID / NOT_EXISTS / READ_ONLY / PERMISSION_DENIED /
   INSUFFICIENT_SPACE / INVALID_PATH / STORAGE_UNAVAILABLE`）；
5. 「使用此目录」保存为**新计划**的默认数据根。

历史任务使用确认时冻结的路径，不会被移动。外置盘失联时任务进入失败/重试，
不会静默写到系统盘。

---

## 4. 配置 DBAS

### 4.1 准备 DBAS

```bash
cd /Users/apple/Desktop/era5数据dbas
python -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python -m dbas status      # 应能读到 catalog（或提示先 volume register）
```

DBAS 需要可写的项目根（`configs/system.yaml` 的 `home/database.path`），
catalog 默认 `data/catalog.db`。

### 4.2 在 RDH 中启用

「设置 → DBAS 集成」：

| 字段 | 示例 |
|---|---|
| 启用 | 勾选 |
| DBAS 项目目录 | `/Users/apple/Desktop/era5数据dbas` |
| Python 解释器 | `<项目>/.venv/bin/python`（留空自动找 `.venv/bin/python`） |
| 目标 Dataset ID | 可留空；留空用清单建议值 |
| 目标 Volume ID | 可留空；留空用清单建议值 |
| 导入方式 | `reference`（默认，不复制）或 `copy` |
| 自动导入 | 下载与验证全部通过后自动提交 |
| 超时 | 默认 600 s |

保存后点「测试连接」，应显示 `可连接 / PASS`。
配置文件写入 `<状态根>/dbas.json`（0600），不含任何凭据。

---

## 5. 第一次数据交接

1. 在「AI 助手」描述需求 → 确认下载计划 → 开始下载；
2. 下载中心实时显示进度/速度/ETA；完成后自动进入完整性验证；
3. 打开任务详情 →「DBAS 数据交接」：
   - 「导出清单」只生成 `RDH Dataset Export Manifest v1`；
   - 「发送到 DBAS」提交导入；
4. 成功后显示 `已登记 · Dataset <id> · 文件 n/n 验证通过`；
5. 在 DBAS 查看：

```bash
cd /Users/apple/Desktop/era5数据dbas
.venv/bin/python -m dbas dataset show <dataset_id>
.venv/bin/python -m dbas dataset show <dataset_id> --json
```

如果 DBAS 不可用：请求保留在 `IMPORT_REQUESTED`；恢复后点「同步待处理」或单条「重试导入」。

---

## 6. 故障排查

| 现象 | 检查 |
|---|---|
| `数据源配置未就绪` | `configs/sources.yaml` 凭据/环境变量 |
| 磁盘显示只读 | 系统盘根目录在 macOS 上只读；改用 `~/ResearchData` 或外置卷 |
| DBAS `可连接=否` | 项目路径、Python 解释器、`python -m dbas status` |
| 导入 `validation_failed` | 文件缺失/大小/SHA-256 不符；看任务详情与 `dbas_imports.error` |
| 导入 `NEEDS_ATTENTION` | 清单不完整或路径越界；重新导出并检查文件 |
| WebSocket 断开 | 下载不受影响；页面会自动重连并带 `since` 回放 |
| 端口被占用 | `--port <free>`；`rdh-api` 默认 8765 |

日志：应用状态根下 `logs/`（若启用）；API `/api/system/logs`。
