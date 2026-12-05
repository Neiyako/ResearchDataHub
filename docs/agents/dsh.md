# DSH 接入

RDH 只依赖标准 MCP over **stdio**，不依赖 DSH 的任何私有协议。
本仓库**不猜测** DSH 的配置文件格式；请按 DSH 当前文档把以下参数写入其 MCP 配置。

## 参数

```text
transport: stdio
command:   rdh-mcp
args:      []
env:       RDH_ROOT=<状态根，默认 ~/.rdh>
```

若 DSH 支持工作目录，建议设为 RDH 仓库根目录，以便找到 `configs/defaults.yaml`；
也可以显式传参数：

```text
command: rdh-mcp
args:    ["--config", "/absolute/path/configs/defaults.yaml", "--root", "/home/you/.rdh"]
```

## Skills

DSH 是否支持 Agent Skills 以其当前文档为准。canonical `SKILL.md` 在仓库
[`skills/`](../../skills/)，可按 DSH 支持的方式引用。

## 确认连接

在 DSH 中调用任一 RDH 工具，例如：

```text
search_datasets(query="ERA5")
```

返回统一信封 `{ok, data, error, meta}` 即表示连接正常。

## 已知限制

- 本版本没有在真实 DSH 会话中做端到端验证。
- 若 DSH 只支持 SSE/HTTP 传输，需要额外的桥接进程；RDH 本身只提供 stdio。
- 若 DSH 需要认证或环境变量白名单，请把 `RDH_ROOT` 加入允许列表。
