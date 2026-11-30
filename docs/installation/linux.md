# Linux 安装

要求：常见发行版，Python 3.12 或更高版本。

## 系统依赖

不同发行版包名不同，通常需要：

- Python 3.12+ 与 `venv` 模块；
- 编译工具链（仅当某个依赖没有预编译 wheel 时需要）；
- NetCDF 科学检查依赖可选：`xarray`、`netCDF4`。

Debian/Ubuntu 示例：

```bash
sudo apt-get install python3 python3-venv python3-pip
```

Fedora 示例：

```bash
sudo dnf install python3 python3-pip
```

RDH 不假定 systemd 或任何特定服务管理器；它以 CLI 与 stdio MCP 运行。

## 安装

```bash
git clone https://github.com/Neiyako/ResearchDataHub.git
cd ResearchDataHub
./scripts/install.sh --dry-run
./scripts/install.sh
```

## 手动安装

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[api,mcp,sci]"
rdh init
rdh doctor
```

## 启动与使用

```bash
rdh doctor
rdh source list
rdh agent bootstrap
```

MCP 注册（Claude Code 示例）：

```bash
claude mcp add --transport stdio --env RDH_ROOT="$HOME/.rdh" rdh-mcp -- rdh-mcp
```

## 后台运行

RDH 没有内置守护进程。长时间下载请在 `tmux` / `screen` 中运行：

```bash
tmux new -s rdh
rdh task run <plan_id>
```

任务状态保存在 SQLite，进程中断后重新执行同一计划即可恢复。

## 更新与卸载

```bash
git pull
.venv/bin/python -m pip install -e ".[api,mcp,sci]"
.venv/bin/rdh db migrate
./scripts/uninstall.sh --yes   # 保留 ~/.rdh
```

## 说明

本版本未在 Linux 之外的平台做安装验证，也未在多个发行版上逐一验证。
