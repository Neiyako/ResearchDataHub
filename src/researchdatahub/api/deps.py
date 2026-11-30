"""FastAPI 依赖：从应用状态取组合根与执行管理器。"""

from __future__ import annotations

from fastapi import Request

from researchdatahub.api.context import AppContext
from researchdatahub.api.runner import ExecutionManager

__all__ = ["get_context", "get_runner"]


def get_context(request: Request) -> AppContext:
    """返回进程内唯一的应用上下文。"""
    context: AppContext = request.app.state.context
    return context


def get_runner(request: Request) -> ExecutionManager:
    """返回执行管理器。"""
    runner: ExecutionManager = request.app.state.runner
    return runner
