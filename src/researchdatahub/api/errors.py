"""HTTP 错误映射：把结构化异常转成稳定的 JSON 信封。

前端只依赖 ``error.code``；``error.message`` 给人看；``error.detail`` 可选。
任何异常信息都不得包含凭据——凭据相关异常在 studio 层已做脱敏。
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from researchdatahub.core.errors import ConfigError, RdhError
from researchdatahub.core.redaction import redact_object, redact_text, secret_values
from researchdatahub.studio.errors import (
    AIProviderError,
    AIServiceUnavailableError,
    PlanNotConfirmableError,
    PlanNotFoundError,
    PlanStateError,
    SecretStoreError,
    StudioError,
)

__all__ = ["error_payload", "install_error_handlers"]


def _status_for(exc: Exception) -> int:
    from researchdatahub.api.downloads_service import DownloadViewNotFoundError

    if isinstance(exc, (PlanNotFoundError, DownloadViewNotFoundError)):
        return 404
    if isinstance(exc, PlanNotConfirmableError):
        return 409
    if isinstance(exc, PlanStateError):
        return 409
    if isinstance(exc, AIServiceUnavailableError):
        return 503
    if isinstance(exc, AIProviderError):
        return 502
    if isinstance(exc, SecretStoreError):
        return 500
    if isinstance(exc, StudioError):
        return 400
    if isinstance(exc, ConfigError):
        return 500
    if isinstance(exc, RdhError):
        return 400
    return 500


def error_payload(exc: Exception) -> dict[str, object]:
    """构造错误信封。未知异常不泄露堆栈，只给类型名。"""
    if isinstance(exc, RdhError):
        secrets = secret_values()
        detail = redact_object(dict(exc.detail or {}), secrets)
        return {
            "error": {
                "code": getattr(exc, "code", type(exc).__name__),
                "message": redact_text(exc.message, secrets),
                "detail": detail or None,
            }
        }
    return {
        "error": {
            "code": "internal_error",
            "message": "服务器内部错误",
            "detail": {"type": type(exc).__name__},
        }
    }


def install_error_handlers(app: FastAPI) -> None:
    """注册全局异常处理器。"""

    @app.exception_handler(RdhError)
    async def _rdh_error(_request: Request, exc: RdhError) -> JSONResponse:
        return JSONResponse(status_code=_status_for(exc), content=error_payload(exc))

    @app.exception_handler(Exception)
    async def _unexpected(_request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=500, content=error_payload(exc))
