"""统一进度事件模型与进程内事件总线。

设计边界
--------
* **引擎只产生事实**：传输层每写一个 chunk 调一次 ``on_progress``，worker 只在关键
  生命周期节点发布事件。事件不承担业务决策。
* **总线不做持久化**：内存 ring buffer 只服务在线订阅者；跨重启回放由
  :mod:`researchdatahub.progress.journal` 的 SQLite 日志负责。
* **慢客户端不能拖慢引擎**：每个订阅者是独立的有界队列；队列满时优先丢进度事件，
  生命周期事件不会被静默丢弃（重连时用快照 + 序号补齐）。

事件序号
--------
``sequence`` 是进程内单调递增的全局序号；启动时由事件日志的 ``MAX(sequence)``
续接，因此同一次安装内跨重启仍可比较、可回放。``event_id`` 是随机唯一 ID，
用于客户端去重（同一事件可能因重连被重放）。
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

__all__ = [
    "DEFAULT_RETENTION",
    "EventBroker",
    "EventType",
    "ProgressEvent",
    "Subscription",
]

DEFAULT_RETENTION = 4000
"""内存中保留的最近事件数。按 4 Hz/任务、10 个并发任务估算可覆盖约 100 秒。"""


class EventType(StrEnum):
    """稳定的机器可读事件类型（只增不改；未知类型客户端应忽略）。"""

    TASK_CREATED = "task.created"
    TASK_QUEUED = "task.queued"
    TASK_STARTED = "task.started"
    TASK_PROGRESS = "task.progress"
    TASK_SPEED_UPDATED = "task.speed.updated"
    TASK_FILE_COMPLETED = "task.file.completed"
    TASK_FILE_FAILED = "task.file.failed"
    TASK_RETRY_STARTED = "task.retry.started"
    TASK_PAUSED = "task.paused"
    TASK_RESUMED = "task.resumed"
    TASK_CANCELLED = "task.cancelled"
    TASK_DOWNLOAD_COMPLETED = "task.download.completed"
    TASK_VALIDATION_STARTED = "task.validation.started"
    TASK_VALIDATION_COMPLETED = "task.validation.completed"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"

    SOURCE_HEALTH_UPDATED = "source.health.updated"
    SOURCE_WORKER_UPDATED = "source.worker.updated"
    SOURCE_QUEUE_UPDATED = "source.queue.updated"
    SOURCE_SPEED_UPDATED = "source.speed.updated"
    SOURCE_RATE_LIMITED = "source.rate_limited"

    DBAS_IMPORT_REQUESTED = "dbas.import.requested"
    DBAS_IMPORT_COMPLETED = "dbas.import.completed"
    DBAS_IMPORT_FAILED = "dbas.import.failed"


#: 生命周期事件：不得因客户端队列满而被优先丢弃。
LIFECYCLE_TYPES = frozenset(EventType) - {EventType.TASK_PROGRESS, EventType.TASK_SPEED_UPDATED}


@dataclass(frozen=True, slots=True)
class ProgressEvent:
    """一条可序列化、可回放的进度事件。"""

    event_id: str
    event_type: str
    task_id: str | None
    plan_id: str | None
    job_id: str | None
    source_id: str | None
    request_id: str | None
    timestamp: str
    sequence: int
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON 友好视图（字段名固定，前端按契约消费）。"""
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "task_id": self.task_id,
            "plan_id": self.plan_id,
            "job_id": self.job_id,
            "source_id": self.source_id,
            "request_id": self.request_id,
            "timestamp": self.timestamp,
            "sequence": self.sequence,
            "payload": self.payload,
        }


class Journal(Protocol):
    """事件日志的最小写入接口（默认实现见 ``progress.journal``）。"""

    def record(self, event: ProgressEvent) -> None: ...

    def max_sequence(self) -> int: ...


class Subscription:
    """一个 WebSocket 连接的订阅句柄（跨线程安全）。"""

    __slots__ = ("_closed", "dropped", "loop", "queue")

    def __init__(self, loop: asyncio.AbstractEventLoop, *, maxsize: int = 1000) -> None:
        self.loop = loop
        self.queue: asyncio.Queue[ProgressEvent] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0
        self._closed = False

    def offer(self, event: ProgressEvent) -> None:
        """从任意线程投递事件；事件循环已关闭时静默忽略。"""
        if self._closed:
            return
        try:
            self.loop.call_soon_threadsafe(self._put, event)
        except RuntimeError:
            self._closed = True

    def _put(self, event: ProgressEvent) -> None:
        if self._closed:
            return
        if self.queue.full():
            # 慢客户端：移除队列里最旧的一条**进度**事件，为新事件腾位置；
            # 生命周期事件不丢。全是生命周期时才丢最旧的一条。
            retained: list[ProgressEvent] = []
            while not self.queue.empty():
                with contextlib.suppress(asyncio.QueueEmpty):
                    retained.append(self.queue.get_nowait())
            removed = False
            for index, item in enumerate(retained):
                if item.event_type not in LIFECYCLE_TYPES:
                    retained.pop(index)
                    removed = True
                    break
            if not removed and retained:
                retained.pop(0)
            self.dropped += 1
            for item in retained:
                with contextlib.suppress(asyncio.QueueFull):
                    self.queue.put_nowait(item)
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:  # pragma: no cover - 竞态兜底
            self.dropped += 1

    def close(self) -> None:
        """停止投递（幂等）。"""
        self._closed = True


class EventBroker:
    """线程安全的事件总线：发布、订阅、按序号回放。"""

    def __init__(
        self,
        *,
        retention: int = DEFAULT_RETENTION,
        journal: Journal | None = None,
        clock: Callable[[], datetime] | None = None,
        start_sequence: int = 0,
    ) -> None:
        if retention < 1:
            raise ValueError("retention must be >= 1")
        self._events: deque[ProgressEvent] = deque(maxlen=retention)
        self._journal = journal
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        self._subscribers: set[Subscription] = set()
        initial = max(start_sequence, journal.max_sequence() if journal is not None else 0)
        self._sequence = initial
        self._published = 0
        self._dropped = 0
        self._live: dict[str, dict[str, Any]] = {}

    # -- 读取 ------------------------------------------------------------ #
    @property
    def sequence(self) -> int:
        """最新事件的序号（没有事件时为启动序号）。"""
        with self._lock:
            return self._sequence

    @property
    def oldest_sequence(self) -> int | None:
        """内存中仍保留的最旧事件序号。"""
        with self._lock:
            return self._events[0].sequence if self._events else None

    def stats(self) -> dict[str, int]:
        """总线健康指标（测试 / 诊断用）。"""
        with self._lock:
            return {
                "sequence": self._sequence,
                "retained": len(self._events),
                "published": self._published,
                "dropped": self._dropped,
                "subscribers": len(self._subscribers),
            }

    def events_since(self, since: int) -> tuple[list[ProgressEvent], bool]:
        """返回序号 ``> since`` 的内存事件，以及是否存在无法回放的缺口。

        缺口为 ``True`` 时客户端必须丢弃本地增量状态并重新取快照（resync）。
        """
        with self._lock:
            oldest = self._events[0].sequence if self._events else None
            gap = oldest is not None and since < oldest - 1
            items = [event for event in self._events if event.sequence > since]
        return items, gap

    # -- 发布 ------------------------------------------------------------ #
    def publish(
        self,
        event_type: EventType | str,
        *,
        task_id: str | None = None,
        plan_id: str | None = None,
        job_id: str | None = None,
        source_id: str | None = None,
        request_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> ProgressEvent:
        """发布一条事件；返回构造出的不可变事件对象。"""
        # 取号、构造与入队必须在同一临界区：分开加锁会让后取号的事件先进入 deque，
        # 造成 seq 乱序，重连回放因此漏事件。
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
            event = ProgressEvent(
                event_id=f"evt-{uuid.uuid4().hex}",
                event_type=str(event_type),
                task_id=task_id,
                plan_id=plan_id,
                job_id=job_id,
                source_id=source_id,
                request_id=request_id,
                timestamp=self._clock().isoformat(),
                sequence=sequence,
                payload=dict(payload or {}),
            )
            if len(self._events) == self._events.maxlen:
                self._dropped += 1
            self._events.append(event)
            self._published += 1
            subscribers = tuple(self._subscribers)
        if self._journal is not None:
            self._journal.record(event)
        for subscription in subscribers:
            subscription.offer(event)
        return event

    # -- 订阅 ------------------------------------------------------------ #
    def subscribe(self, loop: asyncio.AbstractEventLoop, *, maxsize: int = 1000) -> Subscription:
        """创建一个异步订阅者；调用方负责 :meth:`unsubscribe`。"""
        subscription = Subscription(loop, maxsize=maxsize)
        with self._lock:
            self._subscribers.add(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        """移除订阅者（幂等）。"""
        with self._lock:
            self._subscribers.discard(subscription)
        subscription.close()

    # -- 在线状态（快照叠加，不落库） ------------------------------------ #
    def update_live(self, task_id: str, data: dict[str, Any]) -> None:
        """记录一个运行中任务的实时统计（供 WS 快照叠加）。"""
        with self._lock:
            self._live[task_id] = dict(data)

    def remove_live(self, task_id: str) -> None:
        """任务进入终态后移除实时统计（DB 快照从此为准）。"""
        with self._lock:
            self._live.pop(task_id, None)

    def live_snapshot(self) -> dict[str, dict[str, Any]]:
        """返回运行中任务的实时统计副本。"""
        with self._lock:
            return {task_id: dict(data) for task_id, data in self._live.items()}

    def close(self) -> None:
        """关闭全部订阅（进程退出时调用；不关闭事件日志，由持有者负责）。"""
        with self._lock:
            subscribers = tuple(self._subscribers)
            self._subscribers.clear()
            self._live.clear()
        for subscription in subscribers:
            subscription.close()
