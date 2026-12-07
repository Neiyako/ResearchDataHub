"""进度事件总线与日志的行为测试。"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from pathlib import Path

from researchdatahub.config.models import ManifestConfig
from researchdatahub.manifest.connection import ManifestConnectionFactory
from researchdatahub.progress import EventBroker, EventType, ProgressJournal


def test_publish_assigns_monotonic_sequence_and_event_ids() -> None:
    broker = EventBroker()
    first = broker.publish(EventType.TASK_STARTED, task_id="t1", plan_id="p1")
    second = broker.publish(EventType.TASK_PROGRESS, task_id="t1", plan_id="p1")
    assert second.sequence == first.sequence + 1
    assert first.event_id != second.event_id
    assert first.event_type == "task.started"
    assert first.to_dict()["task_id"] == "t1"


def test_concurrent_publish_keeps_sequence_and_queue_order() -> None:
    """多线程并发发布时，deque 顺序必须与序号严格一致（否则重连回放漏事件）。"""
    broker = EventBroker(retention=1000)
    barrier = threading.Barrier(8)

    def worker() -> None:
        barrier.wait()
        for _ in range(50):
            broker.publish(EventType.TASK_PROGRESS, task_id="t1")

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    replay, gap = broker.events_since(0)
    sequences = [event.sequence for event in replay]
    assert gap is False
    assert sequences == list(range(1, 401))
    assert sequences == sorted(sequences)


def test_events_since_replays_and_detects_gap() -> None:
    broker = EventBroker(retention=2)
    one = broker.publish(EventType.TASK_QUEUED, task_id="t1")
    two = broker.publish(EventType.TASK_STARTED, task_id="t1")
    three = broker.publish(EventType.TASK_COMPLETED, task_id="t1")
    replay, gap = broker.events_since(one.sequence)
    assert [event.sequence for event in replay] == [two.sequence, three.sequence]
    assert gap is False
    replay_old, gap_old = broker.events_since(0)
    assert gap_old is True, "最旧事件已被淘汰时必须要求客户端重新取快照"
    assert [event.sequence for event in replay_old] == [two.sequence, three.sequence]


def test_lifecycle_event_wins_over_progress_when_queue_is_full() -> None:
    broker = EventBroker()
    loop = asyncio.new_event_loop()
    try:
        subscription = broker.subscribe(loop, maxsize=1)
        broker.publish(EventType.TASK_PROGRESS, task_id="t1", payload={"bytes_written": 1})
        broker.publish(EventType.TASK_PROGRESS, task_id="t1", payload={"bytes_written": 2})
        broker.publish(EventType.TASK_COMPLETED, task_id="t1")
        loop.run_until_complete(asyncio.sleep(0.05))
        retained = subscription.queue.get_nowait()
        assert retained.event_type == EventType.TASK_COMPLETED
        assert subscription.dropped >= 1
    finally:
        loop.close()


def test_new_progress_replaces_old_progress_when_queue_is_full() -> None:
    broker = EventBroker()
    loop = asyncio.new_event_loop()
    try:
        subscription = broker.subscribe(loop, maxsize=1)
        first = broker.publish(EventType.TASK_PROGRESS, task_id="t1", payload={"bytes_written": 1})
        second = broker.publish(EventType.TASK_PROGRESS, task_id="t1", payload={"bytes_written": 2})
        loop.run_until_complete(asyncio.sleep(0.05))
        retained = subscription.queue.get_nowait()
        assert retained.event_id == second.event_id
        assert retained.event_id != first.event_id
        assert subscription.dropped == 1
    finally:
        loop.close()


def test_live_snapshot_tracks_running_tasks() -> None:
    broker = EventBroker()
    broker.update_live("t1", {"bytes_written": 10, "plan_id": "p1"})
    assert broker.live_snapshot()["t1"]["bytes_written"] == 10
    broker.remove_live("t1")
    assert broker.live_snapshot() == {}


def test_journal_persists_lifecycle_only_and_resumes_sequence(tmp_path: Path) -> None:
    db_path = tmp_path / "manifest.db"
    factory = ManifestConnectionFactory(db_path, config=ManifestConfig())
    factory.initialize()
    journal = ProgressJournal(db_path, flush_interval_seconds=0.02)
    try:
        broker = EventBroker(journal=journal)
        started = broker.publish(EventType.TASK_STARTED, task_id="t1")
        broker.publish(EventType.TASK_PROGRESS, task_id="t1", payload={"bytes_written": 5})
        completed = broker.publish(EventType.TASK_COMPLETED, task_id="t1")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and journal.stats()["written"] < 2:
            time.sleep(0.02)
    finally:
        journal.close()
    with sqlite3.connect(db_path) as connection:
        rows = connection.execute(
            "SELECT sequence, event_type FROM progress_events ORDER BY sequence"
        ).fetchall()
    assert [row[1] for row in rows] == ["task.started", "task.completed"]
    assert [row[0] for row in rows] == [started.sequence, completed.sequence]
    resumed = ProgressJournal(db_path)
    try:
        assert resumed.max_sequence() == completed.sequence
        replay = resumed.read_since(0)
        assert [item["event_type"] for item in replay] == [
            "task.started",
            "task.completed",
        ]
    finally:
        resumed.close()
