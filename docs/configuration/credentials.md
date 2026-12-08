# 凭据

RDH 不保存密码或 token 的字面值。凭据只以**引用**形式出现在配置里，由 loader 在运行时展开。

## 支持的形式

| 形式 | 示例 | 说明 |
|---|---|---|
| 环境变量 | `env:CDSAPI_KEY` | 最常用；未设置时校验失败并点名变量 |
| 文件 | `file:~/.cdsapirc` | 读取文件内容 |
| keyring | `keyring:service/account` | 可选的系统钥匙串集成 |

## RDH 读取哪些环境变量

| 变量 | 数据源 | 用途 | 读取位置 |
|---|---|---|---|
| `CDSAPI_KEY` | Copernicus CDS | `cdsapi` 个人访问令牌；也作为 CDSE 静态令牌的回退 | `providers/cdsapi*`、`environment/registry.py` |
| `CDSE_TOKEN` | Copernicus Data Space | 预签发 Bearer 令牌（优先于 OAuth 交换） | `providers/copernicus/auth.py` |
| `CDSE_CLIENT_ID` / `CDSE_CLIENT_SECRET` | Copernicus Data Space | OAuth2 `client_credentials` 换取短期 token | `providers/copernicus/auth.py` |
| `EARTHDATA_TOKEN` | NASA Earthdata | EDL Bearer 令牌 | `providers/earthdata/credentials.py` |
| `~/.netrc`（`machine urs.earthdata.nasa.gov`） | NASA Earthdata | 无 token 时的标准 netrc 认证 | `providers/earthdata/credentials.py` |
| `GOOGLE_APPLICATION_CREDENTIALS` 或 `GEE_SA_JSON` | Google Earth Engine | Service Account JSON（文件路径或 JSON 字符串，由 `sources.yaml` 的 `env:` 引用决定） | `sources/gee.py` |

`configs/defaults.yaml` 的 `logging.redact_env` 是日志打码的**变量名清单**；它不读取值，
只告诉日志层哪些值一旦出现必须替换为 `[redacted]`。新增数据源凭据时应同步登记。

## 只在运行时展开

- 配置文件（`configs/sources.yaml`）只出现 `env:NAME` 这样的引用，不出现值；
- loader 展开后把值交给对应适配器，**不写回配置文件**；
- HTTP 头/令牌只在进程内存中存在；CDSE 的 OAuth token 只缓存于内存
  （`CdseTokenCache`），不落盘、不写日志；
- 令牌只放在 `Authorization` / `PRIVATE-TOKEN` 等请求头里，**不放进 URL 查询串**；
  跨源重定向会剥掉 `Authorization`，https→http 降级直接拒绝。

## 常见设置方式

```bash
export CDSAPI_KEY="..."            # Copernicus CDS
export EARTHDATA_TOKEN="..."       # NASA Earthdata
export CDSE_TOKEN="..."            # Copernicus Data Space（静态令牌）
export CDSE_CLIENT_ID="..."        # 或 OAuth client
export CDSE_CLIENT_SECRET="..."
```

设置后在终端里自行保存；**不要**把值写进仓库文件、issue 或聊天记录。

## 检查

```bash
rdh doctor              # 只看是否设置，不打印值
rdh config validate
```

MCP 的 `get_environment_requirements` 只返回凭据**名称**与获取途径；
`check_environment` 只检查存在性。

## 日志、异常、数据库与前端

| 通道 | 行为 | 证据 |
|---|---|---|
| 日志/异常堆栈 | `SecretRedactingFormatter` + `SecretRedactingFilter` 替换已知值，并脱敏 URL 签名参数 | `core/redaction.py`；`test_credential_boundaries.py` |
| MCP 错误信封 | 键名含 `token`/`secret`/`password`/`api_key`/`credential`/`signature` 的值替换为 `[redacted]`，message 不含 `str(exc)` | `interfaces/mcp/errors.py` |
| SQLite `files.origin_uri` | 写入前已脱敏 | `scheduler/worker.py` |
| SQLite `assets.origin_uri` | **保留原始签名 URL**，用于崩溃后恢复/续传；库文件与 WAL/SHM 权限收紧到 `0600` | `manifest/connection.py::_harden_permissions` |
| 任务视图 / MCP 状态 / REST / 前端 | 输出前 `redact_url`，Agent 与浏览器看不到查询串凭据 | `api/task_view.py`、`scheduler/models.py`、`interfaces/mcp/tools/*` |
| 计划扩展 | `planner.duplicates` 与 `planner.template_origin_uri` 只保存脱敏地址 | `planner/planner.py` |

`assets.origin_uri` 的原始保留是**运行期必需**的例外：任务在执行中崩溃时，恢复流程
需要重新拿到同一 URL 才能续传。它不进入任何对外响应；本机其他用户也无法读取数据库。
如果不接受这一残余面，可在任务进入终态后清空该列（会失去崩溃后自动恢复能力）。

## 跨数据源隔离

每个适配器只读取自己声明的 `env:` 引用：CDS 适配器拿不到 `EARTHDATA_TOKEN`，
Earthdata 适配器也拿不到 `CDSAPI_KEY`。凭据解析在适配器构造期完成，不存在全局
“当前凭据”状态；负向测试见 `tests/unit/test_security/test_credential_boundaries.py`
与 `tests/unit/test_source_isolation_entrypoints.py`。

## 删除与轮换

1. 在数据平台吊销/重新生成令牌；
2. 更新本机环境变量（`~/.zshrc` / `~/.bashrc` 或系统钥匙串），重新打开终端或重启
   `rdh-api` / `rdh-mcp` 进程；
3. 需要确认旧进程不再持有凭据时，结束残留的 `rdh-api` 进程（`rdh doctor` 可看到端口占用）；
4. 轮换后跑一次 `rdh doctor` 与 `rdh config validate`，确认只显示“已设置”而不显示值。

## 相关

- [环境变量](environment.md)
- [数据源说明](../providers/)
- [凭据安全模型](../security/CREDENTIAL_SECURITY.md)
