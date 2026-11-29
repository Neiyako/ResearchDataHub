"""Agent 动作审批：模型只能「提议」，执行必须由用户点确认。

为什么需要这一层
----------------
工具清单里没有直接改配置或派发下载的入口。模型调用 ``propose_action`` 只会在
本模块生成一个待批记录，界面据此渲染确认卡片；用户点击后由
``POST /api/approvals/{id}/confirm`` 真正执行。这样：
* 模型无法自说自话地改全局配置；
* 每个动作都有明确的人工确认点；
* 记录一次性消费、15 分钟过期，重启即失效（不落盘）。
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Literal

__all__ = ["ALLOWED_ACTIONS", "Approval", "ApprovalStore"]

ActionKind = Literal[
    "dispatch_download",
    "set_default_provider",
    "set_proxy",
    "retry_failed_files",
    "pause_source",
    "set_storage_root",
    "cleanup_task_files",
    "archive_task_record",
]

ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {
        "dispatch_download",
        "set_default_provider",
        "set_proxy",
        "retry_failed_files",
        "pause_source",
        "set_storage_root",
        "cleanup_task_files",
        "archive_task_record",
    }
)
"""有副作用的动作必须走审批：模型只能提议，用户点确认才执行（第三轮 §5.5）。"""

_TTL_SECONDS = 900


@dataclass(frozen=True)
class Approval:
    """一个待用户确认的动作。``params`` 不含任何凭据。"""

    approval_id: str
    action: str
    params: dict[str, object]
    summary: str
    created_at: float = field(default_factory=time.monotonic)


class ApprovalStore:
    """进程内、一次性的审批队列（线程安全）。"""

    def __init__(self, *, ttl_seconds: float = _TTL_SECONDS) -> None:
        """``ttl_seconds`` 是未确认动作的存活时间。"""
        self._items: dict[str, Approval] = {}
        self._lock = threading.Lock()
        self._ttl = ttl_seconds

    def create(self, action: str, params: dict[str, object], summary: str) -> Approval:
        """登记一个待确认动作；``action`` 必须在白名单内。"""
        if action not in ALLOWED_ACTIONS:
            raise ValueError(f"action {action!r} is not allowed")
        approval = Approval(
            approval_id="apr-" + secrets.token_urlsafe(12),
            action=action,
            params=dict(params),
            summary=summary,
        )
        with self._lock:
            self._prune_locked()
            self._items[approval.approval_id] = approval
        return approval

    def pop(self, approval_id: str) -> Approval | None:
        """取出并删除；过期或不存在返回 ``None``（不可重复执行）。"""
        with self._lock:
            self._prune_locked()
            return self._items.pop(approval_id, None)

    def _prune_locked(self) -> None:
        now = time.monotonic()
        expired = [
            key for key, item in self._items.items() if now - item.created_at > self._ttl
        ]
        for key in expired:
            del self._items[key]
