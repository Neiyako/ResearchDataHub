"""RDH Local API Key：保护 127.0.0.1 上的 REST / WebSocket 入口。

和第三方 AI Key 的区别（两者不能混用）
--------------------------------------
* **本密钥**由 RDH 在本机随机生成，只用于让外部 Agent / CLI / MCP 客户端访问本地服务；
  不上传、不进日志、不进下载计划。
* **第三方 AI Key**由用户从厂商获取，只用于调用 AI，保存位置由 ``studio.secrets`` 管理。

浏览器为什么不需要粘贴本密钥
----------------------------
本地应用由同一进程托管（同源），且只监听回环地址。只有同时满足：

* ``Host`` 是 ``127.0.0.1`` / ``localhost`` / ``[::1]``（挡住 DNS rebinding），且
* 浏览器声明 ``Sec-Fetch-Site: same-origin|none``，或 WebSocket 握手的
  ``Origin`` 是同一回环主机

才允许免密访问。``Origin`` / ``Sec-Fetch-Site`` 本身不是凭据，只有与回环
``Host`` 组合时才作为 CSRF 的附加校验。curl / Agent 不会带这些头，必须显式
提供 ``X-RDH-Key`` 或 ``Authorization: Bearer``；``--allow-remote`` 下一律强制
密钥，浏览器头不再放行。
"""

from __future__ import annotations

import contextlib
import hmac
import json
import logging
import os
import re
import secrets
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from researchdatahub.core.errors import ConfigError

__all__ = [
    "KEY_FILENAME",
    "LocalKeyMiddleware",
    "RedactSecretsFilter",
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
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SECRET_RE = re.compile(r"rdh_[A-Za-z0-9_\-]{8,}")


def _host_name(host: str) -> str:
    """从 ``Host`` 头取主机名（处理端口与 IPv6 方括号）。"""
    value = (host or "").strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else ""
    if value.count(":") == 1:
        return value.rsplit(":", 1)[0]
    return value


def _is_loopback_host(host: str) -> bool:
    return _host_name(host) in _LOOPBACK_HOSTS


def _is_loopback_origin(origin: str, host: str) -> bool:
    """``Origin`` 必须与回环 ``Host`` 精确同源（协议 + 主机 + 端口）。

    只比较主机名会把本机任意端口的页面当成同源：WS 没有 CORS，页面就能读取全部
    任务快照；REST 也可被简单请求触发。端口与 scheme 必须一起比较。
    """
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in _LOOPBACK_HOSTS:
        return False
    expected = f"{parsed.scheme}://{host.strip().lower()}"
    actual = f"{parsed.scheme}://{parsed.netloc.lower()}"
    return actual == expected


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


def is_authorized(headers: object, token: str, *, allow_browser: bool = True) -> bool:
    """按请求头判断是否允许访问本地 API。

    ``headers`` 只需支持 ``.get(name)``（Starlette / 普通 dict 均可）。
    密钥始终有效；浏览器免密仅在 ``allow_browser`` 且 ``Host`` 为回环地址时成立。
    """
    get = headers.get  # type: ignore[attr-defined]
    provided = get("x-rdh-key") or ""
    authorization = get("authorization") or ""
    if authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if provided and hmac.compare_digest(
        provided.encode("utf-8", "surrogateescape"), token.encode("utf-8")
    ):
        return True
    if not allow_browser:
        return False

    host = get("host") or ""
    if not _is_loopback_host(host):
        return False

    site = (get("sec-fetch-site") or "").lower()
    if site in _SAFE_SITES:
        return True

    origin = get("origin")
    return bool(origin and _is_loopback_origin(origin, host))


def websocket_authorized(headers: object, token: str, *, allow_browser: bool = True) -> bool:
    """WebSocket 握手鉴权：只接受握手头密钥或回环同源 ``Origin``。"""
    return is_authorized(headers, token, allow_browser=allow_browser)


class RedactSecretsFilter(logging.Filter):
    """把日志里的本机密钥替换成 ``rdh_***``，防止访问日志落盘泄漏。"""

    def filter(self, record: logging.LogRecord) -> bool:
        """原地改写记录中的密钥后放行。"""
        record.msg = _redact(record.msg)
        if record.args:
            record.args = tuple(_redact(arg) for arg in record.args)
        return True


def _redact(value: object) -> object:
    if isinstance(value, str):
        return _SECRET_RE.sub("rdh_***", value)
    return value


class LocalKeyMiddleware(BaseHTTPMiddleware):
    """仅在启用时拦截 ``/api/*`` 与 ``/ws/*``；静态资源与健康检查保持公开。"""

    def __init__(
        self,
        app: object,
        *,
        token: str,
        enabled: bool = True,
        allow_browser: bool = True,
    ) -> None:
        """``token`` 是本地 API Key；``enabled=False`` 只用于测试。"""
        super().__init__(app)  # type: ignore[arg-type]
        self._token = token
        self._enabled = enabled
        self._allow_browser = allow_browser

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """未鉴权的 ``/api``、``/ws`` 请求返回 401；其余原样放行。"""
        if not self._enabled or request.method == "OPTIONS":
            return await call_next(request)
        path = request.url.path
        if path in _PUBLIC_PATHS or path.startswith("/assets/") or path.startswith("/favicon"):
            return await call_next(request)
        if not (path == "/api" or path.startswith("/api/") or path.startswith("/ws/")):
            return await call_next(request)
        if is_authorized(request.headers, self._token, allow_browser=self._allow_browser):
            return await call_next(request)
        return JSONResponse(
            status_code=401,
            content={
                "error": {
                    "code": "LOCAL_AUTH_REQUIRED",
                    "message": "missing or invalid RDH local API key",
                    "detail": {
                        "hint": (
                            "外部程序请发送 X-RDH-Key: <local_api_key>；密钥文件路径见 rdh app key"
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
