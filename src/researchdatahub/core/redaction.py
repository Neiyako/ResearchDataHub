"""凭据脱敏：日志、异常与结构化输出的统一兜底。

分层
----
1. **主防线是"不把凭据放进输出"**：配置错误只报变量名，能力报告只报凭据键名，
   MCP 信封只保留安全 detail；
2. 本模块提供**兜底**：已知凭证环境变量的值一旦出现在日志文本、异常堆栈或结构化
   对象里，统一替换为 :data:`REDACTED`；
3. 同时提供按键名识别（``token`` / ``secret`` / ``password`` ...），覆盖"值来自
   配置文件而不是环境变量"的情况。

为什么不只做字符串替换
----------------------
简单替换只能覆盖已知值；日志里还可能出现签名 URL、第三方返回的 token 字段。
因此 :func:`redact_object` 会同时按键名递归屏蔽，:func:`redact_url` 会去掉
签名类查询参数。字符串替换是最后一道，不是唯一一道。

边界
----
本模块属于 ``core``，只依赖标准库；不得 import ``config`` / ``transfer`` 等上层包。
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable, Mapping
from typing import Any, Final, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

__all__ = [
    "REDACTED",
    "SECRET_ENV_VARS",
    "SECRET_KEY_MARKERS",
    "SIGNATURE_QUERY_KEYS",
    "SecretRedactingFilter",
    "SecretRedactingFormatter",
    "install_secret_redaction",
    "redact_object",
    "redact_text",
    "redact_url",
    "secret_values",
]

REDACTED: Final[str] = "[redacted]"

SECRET_ENV_VARS: Final[tuple[str, ...]] = (
    "CDSAPI_KEY",
    "CDSE_TOKEN",
    "CDSE_CLIENT_SECRET",
    "EARTHDATA_TOKEN",
    "RDA_API_KEY",
)
"""RDH 实际读取的凭证环境变量。环境变量名本身不是秘密，可以出现在文档与日志里。"""

SECRET_KEY_MARKERS: Final[tuple[str, ...]] = (
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "signature",
    "private_key",
    "access_key",
    "session_key",
)
"""结构化对象的键名里出现这些片段时，值一律屏蔽。"""

SIGNATURE_QUERY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "signature",
        "sig",
        "expires",
        "x-amz-signature",
        "x-amz-credential",
        "x-amz-security-token",
        "x-goog-signature",
        "x-goog-credential",
        "awsaccesskeyid",
        "key-pair-id",
        "policy",
        "token",
        "access_token",
        "id_token",
        "refresh_token",
        "backend_params",
        "state",
        "code",
        "se",
        "sp",
        "sv",
        "sr",
        "spr",
        "skt",
        "ske",
        "sks",
        "skv",
        "skoid",
        "sktid",
        "ses",
        "srt",
    }
)
"""URL 查询串里属于签名/临时凭据的参数名（比较时统一小写）。"""

_MIN_SECRET_LENGTH: Final[int] = 8
"""短于此长度的值不参与文本替换，避免把普通单词打碎。"""

_MAX_URL_CHARS: Final[int] = 512

_URL_PATTERN: Final[re.Pattern[str]] = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)

_URL_KEYS: Final[frozenset[str]] = frozenset(
    {"url", "uri", "origin_uri", "location", "href", "endpoint", "request_url"}
)


def secret_values(
    environ: Mapping[str, str] | None = None,
    *,
    names: Iterable[str] = SECRET_ENV_VARS,
) -> tuple[str, ...]:
    """收集当前环境里已设置、长度足够的凭证值（去重、按长度降序）。

    只用于**比对与打码**，调用方不得把返回值写进日志或返回体。
    """
    env = os.environ if environ is None else environ
    found: set[str] = set()
    for name in names:
        value = env.get(name, "").strip()
        if len(value) >= _MIN_SECRET_LENGTH:
            found.add(value)
    return tuple(sorted(found, key=len, reverse=True))


def redact_text(text: str, secrets: Iterable[str] = ()) -> str:
    """替换文本中的已知 secret 值，并脱敏其中出现的 URL 签名参数。

    URL 处理是必要的：签名地址（CDS/EDS/S3 预签名）里的临时 token 不是环境变量
    的值，单纯替换环境变量值抓不到它。
    """
    result = text
    for secret in sorted({item for item in secrets if item}, key=len, reverse=True):
        result = result.replace(secret, REDACTED)
    return _URL_PATTERN.sub(lambda match: redact_url(match.group(0)), result)


def _key_is_secret(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in SECRET_KEY_MARKERS)


def redact_object(value: Any, secrets: Iterable[str] = ()) -> Any:
    """递归脱敏结构化对象：按键名屏蔽 + 对字符串做值替换。

    返回新对象，不修改入参。``Mapping`` 变成 ``dict``，``list``/``tuple`` 变成 ``list``。
    """
    collected = tuple(secrets)
    return _redact_node(value, collected)


def _redact_node(value: Any, secrets: tuple[str, ...], key: str | None = None) -> Any:
    if isinstance(value, str):
        if key is not None and key.lower() in _URL_KEYS:
            return redact_url(value)
        return redact_text(value, secrets)
    if isinstance(value, Mapping):
        return {
            str(item_key): (
                REDACTED
                if _key_is_secret(str(item_key))
                else _redact_node(item, secrets, str(item_key))
            )
            for item_key, item in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [_redact_node(item, secrets, key) for item in value]
    return value


def redact_url(url: str, *, max_chars: int = _MAX_URL_CHARS) -> str:
    """去掉 URL 里的 userinfo 与签名类查询参数并截断，返回可安全写日志的形式。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return REDACTED
    if not parts.scheme or not parts.netloc:
        return url[:max_chars]
    host = parts.hostname
    if not host:
        return REDACTED
    safe_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    try:
        port = parts.port
    except ValueError:
        return REDACTED
    netloc = safe_host if port is None else f"{safe_host}:{port}"
    pairs = [
        (key, REDACTED if key.lower() in SIGNATURE_QUERY_KEYS else value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
    ]
    safe = urlunsplit((parts.scheme, netloc, parts.path, urlencode(pairs), ""))
    if len(safe) > max_chars:
        return safe[:max_chars] + "...<truncated>"
    return safe


class SecretRedactingFilter(logging.Filter):
    """日志过滤器：把记录消息与参数里的已知凭证值替换掉。

    ``exc_info`` / ``stack_info`` 的文本由 :class:`SecretRedactingFormatter` 兜底，
    因为过滤器拿不到格式化后的堆栈。
    """

    def __init__(self, env_names: Iterable[str] = SECRET_ENV_VARS) -> None:
        super().__init__()
        self._names = tuple(env_names)

    def set_env_names(self, env_names: Iterable[str]) -> None:
        """更新生效的凭证变量名单（启动后从配置重装时使用）。"""
        self._names = tuple(env_names)

    def filter(self, record: logging.LogRecord) -> bool:
        """就地脱敏记录消息与参数后放行（永远返回 ``True``）。"""
        secrets = secret_values(names=self._names)
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg, secrets)
        if record.args:
            record.args = tuple(
                redact_text(arg, secrets) if isinstance(arg, str) else arg for arg in record.args
            )
        if isinstance(record.msg, Mapping):
            record.msg = redact_object(record.msg, secrets)
        return True


class SecretRedactingFormatter(logging.Formatter):
    """在最终格式化输出（含异常堆栈）上做最后一次凭证值替换。"""

    def __init__(
        self,
        fmt: str | None = None,
        datefmt: str | None = None,
        *,
        env_names: Iterable[str] = SECRET_ENV_VARS,
        style: Literal["%", "{", "$"] = "%",
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt, style=style)
        self._names = tuple(env_names)

    def set_env_names(self, env_names: Iterable[str]) -> None:
        """更新生效的凭证变量名单（启动后从配置重装时使用）。"""
        self._names = tuple(env_names)

    def format(self, record: logging.LogRecord) -> str:
        """格式化后对最终文本（含异常堆栈）做一次凭证值/签名 URL 替换。"""
        text = super().format(record)
        return redact_text(text, secret_values(names=self._names))


def install_secret_redaction(
    logger: logging.Logger | None = None,
    *,
    env_names: Iterable[str] = SECRET_ENV_VARS,
    fmt: str | None = None,
    datefmt: str | None = None,
) -> None:
    """给 logger（默认 root）的全部 handler 安装脱敏过滤器与格式化器（幂等）。

    已存在的 :class:`SecretRedactingFilter` 不重复添加；格式化器只在调用方没有显式
    指定时替换，保证「格式化后的堆栈」也被覆盖。
    """
    target = logging.getLogger() if logger is None else logger
    names = tuple(env_names)
    for handler in target.handlers:
        existing_filters = [
            item for item in handler.filters if isinstance(item, SecretRedactingFilter)
        ]
        if existing_filters:
            for item in existing_filters:
                item.set_env_names(names)
        else:
            handler.addFilter(SecretRedactingFilter(names))
        formatter = handler.formatter
        if isinstance(formatter, SecretRedactingFormatter):
            formatter.set_env_names(names)
            continue
        base_fmt = fmt if fmt is not None else getattr(formatter, "_fmt", None)
        base_datefmt = datefmt if datefmt is not None else getattr(formatter, "datefmt", None)
        handler.setFormatter(SecretRedactingFormatter(base_fmt, base_datefmt, env_names=names))
