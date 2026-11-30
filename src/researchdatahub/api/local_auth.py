"""RDH Local API Key：保护 127.0.0.1 上的 REST / WebSocket 入口。

和第三方 AI Key 的区别（两者不能混用）
--------------------------------------
* **本密钥**由 RDH 在本机随机生成，只用于让外部 Agent / CLI / MCP 客户端访问本地服务；
  不上传、不进日志、不进下载计划。
* **第三方 AI Key**由用户从厂商获取，只用于调用 AI，保存位置由 ``studio.secrets`` 管理。

浏览器为什么不需要粘贴本密钥
----------------------------
本地应用由同一进程托管（同源）；浏览器发出的请求带 ``Sec-Fetch-Site: same-origin``，
这个头由浏览器写入，页面脚本无法伪造，因此可以作为"同源网页"的凭据。curl / Agent
不会带这个头，必须显式提供 ``X-RDH-Key`` 或 ``Authorization: Bearer``。
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import secrets
import tempfile
from pathlib import Path

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from researchdatahub.core.errors import ConfigError

__all__ = [
    "KEY_FILENAME",
    "LocalKeyMiddleware",
    "ensure_local_api_key",
    "is_authorized",
    "key_path",
    "load_local_api_key",
    "rotate_local_api_key",
    "websocket_authorized",
]

KEY_FILENAME = "local_api_key"
TOKEN_PREFIX = "rdh_"
_TOKEN_BYTES = 32

_PUBLIC_PATHS = frozenset(
    {"/", "/api/health", "/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
)
_SAFE_SITES = frozenset({"same-origin", "none"})


def key_path(home: Path) -> Path:
    """密钥文件路径：``<storage.root>/local_api_key``（权限 0600）。"""
    return Path(home) / KEY_FILENAME


def load_local_api_key(home: Path) -> str | None:
    """读取已有密钥；文件不存在返回 ``None``，内容非法抛 :class:`ConfigError`。"""
    path = key_path(home)
    if not path.is_file():
        return None
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(
            "cannot read local API key", detail={"path": str(path), "reason": str(exc)}
        ) from exc
    if not token.startswith(TOKEN_PREFIX) or len(token) < len(TOKEN_PREFIX) + 16:
        raise ConfigError(
            "local API key file is malformed",
            detail={"path": str(path), "hint": "删除该文件后重新运行 rdh app init"},
        )
    return token


def _write_key(home: Path, token: str) -> None:
    directory = Path(home)
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        with contextlib.suppress(OSError):
            directory.chmod(0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=".local-key-", dir=directory)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            tmp.chmod(0o600)
        os.replace(tmp, key_path(home))
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ConfigError(
            "cannot write local API key",
            detail={"path": str(key_path(home)), "reason": str(exc)},
        ) from exc


def ensure_local_api_key(home: Path) -> str:
    """存在则返回，不存在则生成 ``rdh_`` + 32 字节随机串并落盘（幂等）。"""
    existing = load_local_api_key(home)
    if existing is not None:
        return existing
    token = TOKEN_PREFIX + secrets.token_urlsafe(_TOKEN_BYTES)
    _write_key(home, token)
    return token


def rotate_local_api_key(home: Path) -> str:
    """生成新密钥并替换旧文件；旧密钥立即失效（进程重启后生效）。"""
    token = TOKEN_PREFIX + secrets.token_urlsafe(_TOKEN_BYTES)
    _write_key(home, token)
    return token


def is_authorized(headers: object, token: str) -> bool:
    """按请求头判断是否允许访问本地 API。

    ``headers`` 只需支持 ``.get(name)``（Starlette / 普通 dict 均可）。
    """
    get = headers.get  # type: ignore[attr-defined]
    provided = get("x-rdh-key") or ""
    authorization = get("authorization") or ""
    if authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if provided and hmac.compare_digest(provided, token):
        return True

    site = (get("sec-fetch-site") or "").lower()
    if site in _SAFE_SITES:
        return True

    origin = get("origin")
    host = get("host")
    if origin and host:
        return origin in {f"http://{host}", f"https://{host}"}
    return False


def websocket_authorized(headers: object, query_token: str | None, token: str) -> bool:
    """WebSocket 握手鉴权：查询串 ``?token=``、同源头或同源 Origin。"""
    if query_token and hmac.compare_digest(query_token, token):
        return True
    return is_authorized(headers, token)


class LocalKeyMiddleware(BaseHTTPMiddleware):
    """仅在启用时拦截 ``/api/*`` 与 ``/ws/*``；静态资源与健康检查保持公开。"""

    def __init__(self, app: object, *, token: str, enabled: bool = True) -> None:
        """``token`` 是本地 API Key；``enabled=False`` 只用于测试。"""
        super().__init__(app)  # type: ignore[arg-type]
        self._token = token
        self._enabled = enabled

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """未鉴权的 ``/api``、``/ws`` 请求返回 401；其余原样放行。"""
        if not self._enabled or request.method == "OPTIONS":
            return await call_next(request)
        path = request.url.path
        if path in _PUBLIC_PATHS or path.startswith("/assets/") or path.startswith("/favicon"):
            return await call_next(request)
        if not (path == "/api" or path.startswith("/api/") or path.startswith("/ws/")):
            return await call_next(request)
        if is_authorized(request.headers, self._token):
            return await call_next(request)
        return JSONResponse(
            status_code=401,
            content={
                "error": {
                    "code": "LOCAL_AUTH_REQUIRED",
                    "message": "missing or invalid RDH local API key",
                    "detail": {
                        "hint": (
                            "外部程序请发送 X-RDH-Key: <local_api_key>；"
                            "密钥文件路径见 rdh app key"
                        )
                    },
                }
            },
            headers={"www-authenticate": 'Bearer realm="rdh-local"'},
        )


def public_key_info(home: Path) -> dict[str, object]:
    """给 CLI 展示用：路径、是否已生成、长度（**绝不返回密钥本身**）。"""
    token = load_local_api_key(home)
    return {
        "path": str(key_path(home)),
        "exists": token is not None,
        "length": len(token) if token else 0,
        "prefix": TOKEN_PREFIX,
        "json_hint": json.dumps({"path": str(key_path(home))}, ensure_ascii=False),
    }
