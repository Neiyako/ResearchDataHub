"""Planning Studio 的结构化异常。

所有异常继承 :class:`researchdatahub.core.errors.RdhError`，因此 CLI / MCP / API
可以共用同一套 ``code`` 渲染与退出码逻辑。
"""

from __future__ import annotations

from researchdatahub.core.errors import RdhError

__all__ = [
    "AIProviderError",
    "AIServiceUnavailableError",
    "PlanNotConfirmableError",
    "PlanNotFoundError",
    "PlanStateError",
    "SecretStoreError",
    "StudioError",
]


class StudioError(RdhError):
    """Planning Studio 的公共基类。"""


class PlanNotFoundError(StudioError):
    """请求的计划或版本不存在。"""


class PlanStateError(StudioError):
    """计划状态不允许当前动作（例如确认一份未校验的计划）。"""


class PlanNotConfirmableError(StudioError):
    """计划未通过本地校验，禁止确认。"""


class AIProviderError(StudioError):
    """AI Provider 配置或调用失败；``detail`` 里不含任何凭据。"""


class AIServiceUnavailableError(AIProviderError):
    """AI 服务不可达或超时。下载引擎不得依赖它，已确认的计划照常执行。"""


class SecretStoreError(StudioError):
    """凭据存储不可用（keyring 与受限文件都失败）。"""
