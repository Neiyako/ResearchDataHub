# Agent 接入排障

## MCP 客户端看不到 rdh-mcp

1. `rdh-mcp --version` 能否直接运行？失败说明没装 `.[mcp]` 或不在 `PATH`。
2. 客户端配置里的 `command` 写绝对路径（虚拟环境常见）。
3. `RDH_ROOT` 是否指向已初始化的目录？先运行 `rdh init --root <dir>`。
4. 重启客户端；多数客户端只在启动时读取 MCP 配置。

## `config_error` / `manifest database does not exist`

MCP Server 不会替你建库：

```bash
rdh init --root ~/.rdh
```

## `MCP SDK is not installed`

```bash
python -m pip install -e ".[mcp]"
```

## 工具调用返回 `not_available`

- `check_environment` / `list_workers` 等依赖可选包；缺包时返回结构化 `not_available`，
  不会伪造结果。按 `error.hint` 安装对应可选依赖。
- `xarray` / `netCDF4` 缺失时，NetCDF 科学检查会标记为 skipped，而不是通过。

## 写操作被拒绝（`approval_invalid`）

`submit_acquisition` 需要 `create_execution_plan` 返回的一次性令牌，且令牌有有效期。
重新生成计划并重新确认。令牌无效时不会产生任何副作用。

## Windows 执行策略

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

只影响当前用户。也可以直接调用 `python -m researchdatahub.cli.main ...` 绕过脚本。

## 路径含空格 / 中文

RDH 使用 `pathlib`，支持空格与 Unicode 路径。若客户端不解析带空格的 `command`，
改用 JSON 数组形式（如 OpenCode 的 `"command": ["rdh-mcp"]`）或把可执行文件放在无空格路径。

## 仍然无法连接

收集以下信息：

```bash
rdh version
rdh doctor
rdh-mcp --version
rdh-mcp --print-tools > tools.json
```

并附上客户端的 MCP 配置（**不要**包含任何密钥）。
