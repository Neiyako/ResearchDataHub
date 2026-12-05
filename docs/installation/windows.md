# Windows 安装

要求：Windows 10/11，Python 3.12 或更高版本（建议从 python.org 安装并勾选 "Add python.exe to PATH"）。

## 安装

```powershell
git clone https://github.com/Neiyako/ResearchDataHub.git
cd ResearchDataHub
.\scripts\install.ps1 -DryRun      # 先预览
.\scripts\install.ps1
```

脚本会：

1. 创建仓库内 `.venv`；
2. 安装 `researchdatahub[mcp,sci]`（`-NoSci` 可跳过 NetCDF 依赖）；
3. 运行 `rdh db init` 初始化 `%USERPROFILE%\.rdh`；
4. 调用 `scripts\install_skills.ps1` 安装 Agent Skills（`-NoSkills` 可跳过）。

不需要管理员权限。若 PowerShell 阻止脚本执行，可在**当前用户**范围调整策略：

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

只影响当前用户，不修改机器级安全策略。

## 手动安装

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[api,mcp,sci]"
rdh init
rdh doctor
```

## 启动与使用

```powershell
rdh doctor
rdh source list
rdh agent bootstrap
```

MCP 注册（Claude Code 示例）：

```powershell
claude mcp add --transport stdio --env RDH_ROOT="$env:USERPROFILE\.rdh" rdh-mcp -- rdh-mcp
```

Codex 的 MCP 配置见 [Codex 接入](../agents/codex.md)。

## 更新

```powershell
git pull
.\.venv\Scripts\python.exe -m pip install -e ".[api,mcp,sci]"
.\.venv\Scripts\rdh.exe db migrate
```

## 卸载

```powershell
.\scripts\uninstall.ps1          # 预览
.\scripts\uninstall.ps1 -Yes     # 删除 .venv，保留 %USERPROFILE%\.rdh
```

研究数据、Manifest 与凭据不会自动删除。详见 [卸载](../operations/uninstall.md)。

## 说明

本版本未在 Windows 实机执行安装或运行验证；上述步骤按代码与脚本的跨平台实现编写。
