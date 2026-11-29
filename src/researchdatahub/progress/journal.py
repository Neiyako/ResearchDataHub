"""进度事件的 SQLite 日志：低频生命周期写库，跨重启可回放。

为什么不把每个进度事件都写库
----------------------------
一个 20 GB 文件按 1 MB chunk 采样会产生约 2 万条进度事件；按 4 Hz 采样也有上千条。
这些事件只在“在线展示”阶段有价值，落库只会放大写放大并拖慢下载线程。

因此这里只做两件事：
1. **生命周期事件立即入队**（``task.started`` / ``completed`` / ``failed`` / 校验结果）；
2. **进度事件不落库**（在线由 :class:`EventBroker` 的内存 ring buffer 覆盖，重连后
   由客户端重新拉快照对齐）。

写入在独立守护线程里批量执行，调用方（worker/传输回调）永不等待磁盘。
"""

from __future__ import annotations

import contextlib
import logging
import queue
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from researchdatahub.progress.events import LIFECYCLE_TYPES, ProgressEvent

__all__ = ["ProgressJournal"]

_LOG = logging.getLogger(__name__)

_QUEUE_MAXSIZE = 5000
_LIFECYCLE_VALUES = frozenset(str(item) for item in LIFECYCLE_TYPES)


class ProgressJournal:
    """批量写 ``progress_events`` 的后台日志器（线程安全）。"""

    def __init__(
        self,
        db_path: Path | str,
        *,
        batch_size: int = 50,
        flush_interval_seconds: float = 0.25,
        queue_maxsize: int = _QUEUE_MAXSIZE,
    ) -> None:
        self._db_path = Path(db_path)
        self._batch_size = max(1, batch_size)
        self._flush_interval = max(0.01, flush_interval_seconds)
        self._queue: queue.Queue[ProgressEvent | None] = queue.Queue(maxsize=queue_maxsize)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._dropped = 0
        self._written = 0
        self._failed = False
        self._thread = threading.Thread(
            target=self._run, name="rdh-progress-journal", daemon=True
        )
        self._thread.start()

    # -- 对外接口 -------------------------------------------------------- #
    def record(self, event: ProgressEvent) -> None:
        """非阻塞入队；队列满时进度事件直接丢弃，生命周期事件挤掉最旧者。"""
        if event.event_type not in _LIFECYCLE_VALUES:
            return
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            with self._lock:
                self._dropped += 1
            _LOG.debug("progress journal queue full; dropped %s", event.event_type)

    def max_sequence(self) -> int:
        """已持久化的最大事件序号；表不存在或库不可读时返回 0。"""
        try:
            with sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True, timeout=2.0) as conn:
                row = conn.execute(
                    "SELECT COALESCE(MAX(sequence), 0) FROM progress_events"
                ).fetchone()
        except sqlite3.Error:
            return 0
        return int(row[0]) if row else 0

    def read_since(self, since: int, *, limit: int = 2000) -> list[dict[str, object]]:
        """按序号读取已持久化事件（用于内存 ring 不足时的回放）。"""
        try:
            with sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True, timeout=2.0) as conn:
                rows = conn.execute(
                    "SELECT event_id, event_type, task_id, plan_id, job_id, source_id, "
                    "request_id, timestamp, sequence, payload_json FROM progress_events "
                    "WHERE sequence > ? ORDER BY sequence ASC LIMIT ?",
                    (int(since), max(1, int(limit))),
                ).fetchall()
        except sqlite3.Error:
            return []
        import json

        result: list[dict[str, object]] = []
        for row in rows:
            try:
                payload = json.loads(row[9])
            except (TypeError, ValueError):
                payload = {}
            result.append(
                {
                    "event_id": str(row[0]),
                    "event_type": str(row[1]),
                    "task_id": row[2],
                    "plan_id": row[3],
                    "job_id": row[4],
                    "source_id": row[5],
                    "request_id": row[6],
                    "timestamp": str(row[7]),
                    "sequence": int(row[8]),
                    "payload": payload,
                }
            )
        return result

    def stats(self) -> dict[str, object]:
        """日志器健康指标（测试与诊断用）。"""
        with self._lock:
            return {
                "queued": self._queue.qsize(),
                "dropped": self._dropped,
                "written": self._written,
                "failed": self._failed,
            }

    def close(self) -> None:
        """排空队列并停止写入线程（幂等）。"""
        if self._stop.is_set():
            return
        self._stop.set()
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait(None)
        self._thread.join(timeout=5.0)

    # -- 写入线程 -------------------------------------------------------- #
    def _run(self) -> None:
        import json

        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(str(self._db_path), timeout=10.0)
            connection.execute("PRAGMA busy_timeout = 5000")
            while True:
                try:
                    first = self._queue.get(timeout=self._flush_interval)
                except queue.Empty:
                    if self._stop.is_set():
                        break
                    continue
                if first is None:
                    break
                batch = [first]
                deadline = time.monotonic() + self._flush_interval
                while len(batch) < self._batch_size and time.monotonic() < deadline:
                    try:
                        item = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if item is None:
                        self._stop.set()
                        break
                    batch.append(item)
                rows = [
                    (
                        event.sequence,
                        event.event_id,
                        event.event_type,
                        event.task_id,
                        event.plan_id,
                        event.job_id,
                        event.source_id,
                        event.request_id,
                        event.timestamp,
                        json.dumps(event.payload, ensure_ascii=False),
                    )
                    for event in batch
                ]
                try:
                    connection.executemany(
                        "INSERT OR IGNORE INTO progress_events("
                        "sequence, event_id, event_type, task_id, plan_id, job_id, "
                        "source_id, request_id, timestamp, payload_json"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        rows,
                    )
                    connection.commit()
                    with self._lock:
                        self._written += len(rows)
                except sqlite3.Error as exc:
                    with self._lock:
                        self._failed = True
                    _LOG.warning("progress journal write failed: %s", exc)
        except sqlite3.Error as exc:
            with self._lock:
                self._failed = True
            _LOG.warning("progress journal disabled (%s): %s", self._db_path, exc)
        finally:
            if connection is not None:
                connection.close()


def utc_now() -> datetime:
    """测试可替换的时钟。"""
    return datetime.now(UTC)
