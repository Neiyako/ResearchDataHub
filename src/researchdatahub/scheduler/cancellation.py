"""进程内取消广播：API 的 cancel/pause 立即打断在途传输。

为什么不能只靠心跳
------------------
运行中的 worker 把租约丢失事件作为传输的 ``cancel_event``；该事件平时只由心跳线程
在下一次续约被拒时置位（默认 60 秒一次）。用户点「取消」后，传输仍可能继续写几分钟，
甚至在下一次心跳前完成并提交一个已被取消的任务。

本注册表把“正在执行的 task_id → 事件”暴露给控制面：``cancel``/``pause`` 在状态
转换成功后立即置位事件，传输在下一个 chunk 边界停止（``.part`` 按续传语义保留）。

事件生命周期由执行 worker 负责：注册发生在 ``claim`` 之后、``execute`` 之前；
``execute`` 返回后在 ``finally`` 中注销。控制面在任务不在执行时调用 ``cancel``
只会返回 ``False``，由状态机（``QUEUED → CANCELLED``）自行处理。
"""

from __future__ import annotations

import threading

__all__ = ["CancellationRegistry", "cancellations"]


class CancellationRegistry:
    """任务级取消事件注册表（线程安全）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, threading.Event] = {}

    def register(self, task_id: str, event: threading.Event | None = None) -> threading.Event:
        """登记执行中的任务并返回其取消事件；可复用调用方已有的事件。"""
        with self._lock:
            if event is None:
                event = threading.Event()
            self._events[task_id] = event
            return event

    def unregister(self, task_id: str, event: threading.Event | None = None) -> None:
        """注销任务；``event`` 给定时只移除同一对象，避免误删新一轮执行的事件。"""
        with self._lock:
            if event is None or self._events.get(task_id) is event:
                self._events.pop(task_id, None)

    def cancel(self, task_id: str) -> bool:
        """立即置位该任务的取消事件；任务当前未在执行时返回 ``False``。"""
        with self._lock:
            event = self._events.get(task_id)
            if event is None:
                return False
            event.set()
            return True

    def active(self) -> tuple[str, ...]:
        """当前登记的任务 ID（按字典序，便于诊断/测试）。"""
        with self._lock:
            return tuple(sorted(self._events))


cancellations = CancellationRegistry()
"""进程级单例：执行 worker 与控制面共用。"""
