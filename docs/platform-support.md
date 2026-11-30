# 平台支持

RDH 的核心使用 Python 标准库与跨平台依赖实现，目标平台是 macOS、Linux 与 Windows。
平台差异集中在 `researchdatahub.platform`（系统识别、用户级目录）与传输/存储适配器；
科学业务逻辑不出现平台分支。

## 实现状态

| 平台 | 安装脚本 | 状态 |
|---|---|---|
| Linux | `scripts/install.sh` | 已实现 |
| macOS（Apple Silicon / Intel） | `scripts/install.sh` | 已实现 |
| Windows 10/11 | `scripts/install.ps1` | 已实现 |

**本版本没有执行跨平台测试、安装验证或运行验证。** 上表表示代码与脚本按跨平台方式实现，
不代表已在每个平台实机验证。已知未验证项：

- Windows 上的完整安装与 `rdh-mcp` 连接。
- macOS Apple Silicon 与 Intel 的依赖 wheel 差异。
- 不同 Linux 发行版的系统包名与 Python 版本。

## 运行时约定

- 路径由 `pathlib` 处理，支持空格、Unicode、Windows 盘符与 UNC 路径（由 `pathlib` 决定）。
- 临时文件使用配置的 `temp/` 目录，不依赖 `/tmp`。
- 不假定 Bash、`pkill`、`lsof`、Unix 信号或特定服务管理器。
- 进程内使用线程与租约/心跳，不依赖外部守护进程。
- 文件提交使用原子替换；SQLite 使用 WAL 与 busy timeout。
- 凭据通过环境变量或受控引用提供，不写入项目文件。

## Python 版本

支持 Python 3.12 与 3.13（`pyproject.toml` 声明）。更低版本会在 `rdh doctor` 中报 FAIL。

## 可选依赖

| 功能 | 依赖 | 缺失时 |
|---|---|---|
| MCP Server | `mcp>=1.2` | `rdh-mcp` 启动失败，`rdh doctor` 报 WARN |
| NetCDF 科学检查 | `xarray`、`netCDF4` | 对应检查标记 skipped，不冒充通过 |
| CDS 取数 | `cdsapi` | CDS 路线不可用 |
| S3 传输 | `boto3` | S3 传输不可用 |

## 相关

- [Windows 安装](installation/windows.md)
- [macOS 安装](installation/macos.md)
- [Linux 安装](installation/linux.md)
- [目录约定](configuration/directories.md)
