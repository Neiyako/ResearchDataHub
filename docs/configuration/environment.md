# 环境变量

| 变量 | 作用 | 默认 |
|---|---|---|
| `RDH_APPROVAL_KEY_FILE` | 审批令牌 HMAC 密钥路径 | `<root>/approval.key` |
| `CDSAPI_KEY` | Copernicus CDS 凭据 | 无 |
| `CDSAPI_URL` | CDS API 端点覆盖 | 官方端点 |
| `EARTHDATA_TOKEN` | NASA Earthdata 凭据 | 无 |
| `CDSE_CLIENT_ID` / `CDSE_CLIENT_SECRET` | Copernicus Data Space OAuth2 | 无 |
| `CODEX_HOME` | Codex 配置目录（Skills/配置路径） | `~/.codex` |
| `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` | 代理设置（httpx 读取） | 无 |
| `SSL_CERT_FILE` | 自定义 CA 证书 | 系统默认 |

## 使用建议

- 状态根默认 `~/.rdh`；用 `--root` 或配置 `storage.root` 更换。
- `RDH_HOME` 只有在配置写成 `env:RDH_HOME` 时才生效，不是自动覆盖。
- 凭据放在 shell profile 或系统密钥管理器中，不提交到仓库。
- CI / 自动化环境用秘密注入，不要写进脚本。
- 代理与自签证书只在明确需要时设置；`transfer.verify_tls` 默认开启。

## 示例

```bash
export CDSAPI_KEY="your-token"
rdh doctor
```

Windows PowerShell：

```powershell
$env:CDSAPI_KEY = "your-token"
rdh doctor
```

## 相关

- [凭据](credentials.md)
- [配置参考](../configuration.md)
