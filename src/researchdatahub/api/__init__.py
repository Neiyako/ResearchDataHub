"""ResearchDataHub 2.0 本地 HTTP 服务（FastAPI）。

本包只做**传输层**：参数校验、鉴权边界（本机回环）、错误信封、静态前端托管。
业务规则一律在 ``studio`` / ``scheduler`` / ``storage`` / ``benchmark`` 的服务层。
"""

from __future__ import annotations

__all__ = ["create_app"]

from researchdatahub.api.app import create_app
