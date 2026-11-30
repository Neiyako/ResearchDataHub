# 凭据

RDH 不保存密码或 token 的字面值。凭据只以**引用**形式出现在配置里，由 loader 在运行时展开。

## 支持的形式

| 形式 | 示例 | 说明 |
|---|---|---|
| 环境变量 | `env:CDSAPI_KEY` | 最常用；未设置时校验失败并点名变量 |
| 文件 | `file:~/.cdsapirc` | 读取文件内容 |
| keyring | `keyring:service/account` | 可选的系统钥匙串集成 |

## 常见环境变量

```bash
export CDSAPI_KEY="..."            # Copernicus CDS
export EARTHDATA_TOKEN="..."       # NASA Earthdata
export CDSE_CLIENT_ID="..."        # Copernicus Data Space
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

## 日志与报告

- 日志只打印变量名，不打印值。
- 预签名 URL 中的 `Signature` / `token` 等查询参数会被脱敏。
- 错误信封中键名含 `token` / `secret` / `password` / `api_key` 的值替换为 `[redacted]`。

## 相关

- [环境变量](environment.md)
- [数据源说明](../providers/)
