"""取消广播：控制面置位事件，执行侧立即停止；注册/注销不串轮次。"""

from __future__ import annotations

import threading

from tests.conftest import FIXED_NOW
from tests.unit.test_scheduler.test_control import _seed

from researchdatahub.core.state import TaskState
from researchdatahub.scheduler import TaskControlService
from researchdatahub.scheduler.cancellation import CancellationRegistry, cancellations
from researchdatahub.scheduler.heartbeat import LeaseGuard


def test_register_cancel_and_unregister() -> None:
    registry = CancellationRegistry()
    event = registry.register("task-1")
    assert registry.active() == ("task-1",)
    assert registry.cancel("task-1") is True
    assert event.is_set()
    registry.unregister("task-1", event)
    assert registry.active() == ()
    assert registry.cancel("task-1") is False


def test_register_reuses_supplied_lease_event() -> None:
    registry = CancellationRegistry()
    guard = LeaseGuard()
    lease_event = guard.register("task-1", "rdh-worker-h-1-0")
    assert registry.register("task-1", lease_event) is lease_event
    lease_event.set()
    assert registry.cancel("task-1") is True


def test_unregister_only_removes_matching_event() -> None:
    registry = CancellationRegistry()
    first = registry.register("task-1")
    second = threading.Event()
    registry.register("task-1", second)
    registry.unregister("task-1", first)  # 旧轮次的注销不能删掉新一轮
    assert registry.active() == ("task-1",)
    registry.unregister("task-1", second)
    assert registry.active() == ()


def test_control_plane_cancel_sets_running_event(repo) -> None:
    service = TaskControlService(repo, clock=lambda: FIXED_NOW)
    task = _seed(repo, TaskState.RUNNING)
    event = cancellations.register(task.task_id)
    try:
        service.cancel(task.task_id)
        assert event.is_set()
    finally:
        cancellations.unregister(task.task_id, event)


def test_control_plane_pause_sets_running_event(repo) -> None:
    service = TaskControlService(repo, clock=lambda: FIXED_NOW)
    task = _seed(repo, TaskState.RUNNING, task_id="task-pause")
    event = cancellations.register(task.task_id)
    try:
        service.pause(task.task_id)
        assert event.is_set()
    finally:
        cancellations.unregister(task.task_id, event)
