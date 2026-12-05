# macOS 安装

要求：macOS（Apple Silicon 或 Intel），Python 3.12 或更高版本。

Python 可用 python.org 安装包、`pyenv` 或 Homebrew。**Homebrew 不是必需**。

## 安装

```bash
git clone https://github.com/Neiyako/ResearchDataHub.git
cd ResearchDataHub
./scripts/install.sh --dry-run
./scripts/install.sh
```

脚本会创建仓库内 `.venv`、安装 `researchdatahub[api,mcp,sci]`、初始化 `~/.rdh`，
并调用 `scripts/install_skills.sh`。可用 `--root` 指定外置盘上的状态根。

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

## 外置盘

```bash
./scripts/install.sh --root /Volumes/ResearchSSD/rdh
# 或在已有安装上：
rdh init --root /Volumes/ResearchSSD/rdh
```

迁移已有数据前先停止任务并备份，见 [存储](../configuration/storage.md)。

## 更新

```bash
git pull
.venv/bin/python -m pip install -e ".[api,mcp,sci]"
.venv/bin/rdh db migrate
```

## 卸载

```bash
./scripts/uninstall.sh       # 预览
./scripts/uninstall.sh --yes # 删除 .venv，保留 ~/.rdh
```

## 说明

本版本未在 macOS 实机执行安装或运行验证。Apple Silicon 与 Intel 的差异由依赖是否提供
对应 wheel 决定；Python 3.12/3.13 是受支持的解释器范围。
