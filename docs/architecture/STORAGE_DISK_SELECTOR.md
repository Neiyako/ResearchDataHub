# 存储磁盘选择器

> 实现：`src/researchdatahub/storage/disks.py`、`api/routes_core.py`、`frontend/src/views/SettingsView.vue`
> 目标：把「存储位置」从文本框改成安装程序式的两阶段选择：先选磁盘，再选目录。

---

## 1. 磁盘发现

| 平台 | 数据来源 | 说明 |
|---|---|---|
| macOS | `/` + `/Volumes/*`，`diskutil info -plist`，`os.statvfs` | `diskutil` 提供卷名/文件系统/内部盘/可移动；容量以 `statvfs` 为准 |
| Windows | `GetLogicalDrives` / `GetDriveTypeW` / `GetDiskFreeSpaceExW` / `GetVolumeInformationW` | 通过 `ctypes`，识别可移动/网络盘 |
| Linux | `/proc/mounts` + `statvfs`，`/sys/block/*/removable` | 过滤 pseudo 文件系统 |

**容量口径**：挂载文件系统是事实来源。macOS 的 `diskutil` 对 APFS 容器可能报告
`FreeSpace=0` 或容器总大小（本机实测），因此优先 `statvfs`，`diskutil` 只用于身份信息。

### 1.1 DiskInfo

`disk_id / name / label / mount_point / total_bytes / used_bytes / free_bytes /
used_ratio / filesystem / kind / writable / status / is_system / external / removable /
suggested_path`

`kind ∈ system | external | removable | network | unknown`
`status ∈ ONLINE | READ_ONLY | PERMISSION_DENIED | UNAVAILABLE | UNMOUNTED`

`suggested_path`：系统盘为 `~/ResearchData`（macOS 根卷只读，不能直接在 `/` 下创建）；
其它卷为 `<mount>/ResearchData`。

---

## 2. 目录选择与安全

- 浏览只能发生在所选磁盘挂载点内部；
- `Path.resolve()` 后必须仍在挂载点内，`..` 与符号链接逃逸都会被拒绝；
- 新建目录只接受单段名称，拒绝 `.`/`..`/`/`/`\`；
- 手动输入完整路径后，若目录存在则同步浏览到该目录；若不存在则浏览其父目录
  （这样「新建文件夹」落在用户正在输入的路径下）；
- 最终确认前调用 `probe_directory`，返回结构化状态与剩余空间。

---

## 3. API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/storage/disks?include_network=false` | 真实挂载卷列表 |
| POST | `/api/storage/disks/browse` | 浏览磁盘内目录（`disk_id`, `path`） |
| POST | `/api/storage/disks/probe` | 探测磁盘/目录可写性与空间 |
| POST | `/api/storage/disks/create-dir` | 在磁盘内创建目录 |

磁盘 API 不修改任何设置；保存默认数据根仍走 `PUT /api/storage/settings`。

---

## 4. UI 两阶段

```
第一步：磁盘
  [Macintosh HD  系统磁盘  ONLINE  容量条  总容量/已用/可用/文件系统]
  [Storage SSD   外置磁盘  ONLINE  ...]
第二步：目录
  当前磁盘 / 挂载点
  面包屑 + 上一级 + 子目录列表
  新建文件夹
  完整路径输入 + 检查路径（状态/剩余空间）
  目标磁盘 → 目标目录 → 剩余空间 → 使用此目录
```

「使用此目录」会把它保存为**新计划**的默认数据根；历史任务使用确认时冻结的路径，
不会被移动或中断。

---

## 5. 磁盘异常语义

| 场景 | 行为 |
|---|---|
| 只读 | `status=READ_ONLY`，不能保存为默认位置 |
| 无权限 | `PERMISSION_DENIED`，显示原因 |
| 空间不足 | `INSUFFICIENT_SPACE`，显示所需/剩余 |
| 未挂载/拔出 | `UNAVAILABLE`，不会自动切换其它磁盘 |
| 任务执行中断开 | 写入失败 → `RETRY_WAIT`/`FAILED`；目标路径仍在原卷，不会静默写到系统盘 |
| 磁盘恢复 | 任务由恢复/重试继续；已完成文件保持完整 |

`probe_directory` 的写权限检查使用「立即删除的临时探针文件」，而不是只看 `os.access`。

---

## 6. 验证

| 项 | 结果 | 证据 |
|---|---|---|
| 真实枚举（macOS） | PASS | 浏览器显示 Macintosh HD / WorkBuddy / Antigravity / Recovery，容量与状态正确 |
| 容量口径 | PASS | 系统盘 `free=86.0 GiB / total=460 GiB`（此前 `diskutil` 给 0 B） |
| 两阶段交互 | PASS | 浏览器：选择系统盘 → 目录阶段 → 手动输入 `/tmp` → 新建 `rdh-ui-test` → 状态「可用」→ 保存成功 |
| 越界拒绝 | PASS | `tests/unit/test_storage/test_disks.py`：`..` 与符号链接均 `INVALID_PATH` |
| 未知磁盘 | PASS | `probe_disk` 返回 `UNAVAILABLE`，不猜测替代盘 |
| Windows / Linux 实机 | **NOT_RUN** | 代码存在，仅在 macOS 实机验证 |
