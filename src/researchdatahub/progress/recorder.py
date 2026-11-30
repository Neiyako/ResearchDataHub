"""进度记录器：把传输回调与任务生命周期翻译成统一事件。

三层进度严格分开
----------------
* **Request/Chunk 进度**：传输层每写一个 chunk 就回调；这里按 4 Hz 采样，绝不逐 chunk 发事件。
* **Task/File 进度**：一个用户任务可能是几十个文件级 task；每个 task 一条实时记录。
* **View 聚合**：由 API 层的实时叠加与 DB 快照合并完成，本模块只提供事实。

速度口径
--------
* ``speed_bps``：最近一段时间的瞬时速度（指数滑动平均，避免抖动）；
* ``avg_speed_bps``：从任务开始到现在的平均写入速度；
* ``eta_seconds``：仅在 ``expected_bytes > 0`` 且速度 > 0 时给出，否则 ``None``——
  不伪造精确进度。

采样与合并
----------
``task.progress`` 最多每 0.25 秒一条，``task.speed.updated`` 最多每 1 秒一条；
生命周期事件立即发布（状态变化不可丢）。数据库持久化由事件日志异步批量完成。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from researchdatahub.progress.events import EventBroker, EventType

__all__ = ["ProgressRecorder"]

_PROGRESS_INTERVAL = 0.25
_SPEED_INTERVAL = 1.0
_SPEED_ALPHA = 0.35


@dataclass
class _LiveTask:
    """单个文件级任务的实时统计（只在内存里）。"""

    task_id: str
    plan_id: str | None
    request_id: str | None
    source_id: str | None
    job_id: str | None
    file_name: str
    expected_bytes: int
    attempt: int
    max_attempts: int
    started_monotonic: float
    last_monotonic: float
    last_bytes: int = 0
    start_bytes: int = -1
    bytes_written: int = 0
    speed_bps: float = 0.0
    avg_speed_bps: float = 0.0
    last_progress_emit: float = 0.0
    last_speed_emit: float = 0.0
    phase: str = "download"
    resumed: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def as_payload(self) -> dict[str, Any]:
        """事件与快照共用的字段。"""
        remaining = max(0, self.expected_bytes - self.bytes_written)
        eta = (
            remaining / self.speed_bps
            if self.expected_bytes > 0 and self.speed_bps > 0
            else None
        )
        fraction = (
            min(self.bytes_written / self.expected_bytes, 1.0)
            if self.expected_bytes > 0
            else None
        )
        return {
            "task_id": self.task_id,
            "plan_id": self.plan_id,
            "request_id": self.request_id,
            "source_id": self.source_id,
            "job_id": self.job_id,
            "file_name": self.file_name,
            "phase": self.phase,
            "bytes_written": self.bytes_written,
            "expected_bytes": self.expected_bytes,
            "fraction": fraction,
            "speed_bps": round(self.speed_bps, 3),
            "avg_speed_bps": round(self.avg_speed_bps, 3),
            "eta_seconds": None if eta is None else round(eta, 3),
            "elapsed_seconds": round(self.last_monotonic - self.started_monotonic, 3),
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "resumed": self.resumed,
        }


class ProgressRecorder:
    """一个下载作业的进度记录器（线程安全；绑定一个 ``job_id``）。"""

    def __init__(
        self,
        broker: EventBroker,
        *,
        job_id: str | None = None,
        clock: Any = None,
        monotonic: Any = None,
        progress_interval: float = _PROGRESS_INTERVAL,
        speed_interval: float = _SPEED_INTERVAL,
    ) -> None:
        self._broker = broker
        self._job_id = job_id
        self._clock = clock or (lambda: datetime.now(UTC))
        self._monotonic = monotonic or time.monotonic
        self._progress_interval = max(0.01, progress_interval)
        self._speed_interval = max(self._progress_interval, speed_interval)
        self._tasks: dict[str, _LiveTask] = {}
        self._lock = threading.Lock()

    # -- 生命周期 -------------------------------------------------------- #
    def task_queued(self, task: Any) -> None:
        """任务进入队列（``PLANNED -> QUEUED``）。"""
        self._publish(
            EventType.TASK_QUEUED,
            task,
            {"file_name": task.asset.file_name, "expected_bytes": task.asset.size_bytes},
        )

    def task_started(self, task: Any) -> None:
        """Worker 取得租约、开始传输。"""
        now = self._monotonic()
        live = _LiveTask(
            task_id=task.task_id,
            plan_id=task.plan_id,
            request_id=task.request_id,
            source_id=task.asset.source_id,
            job_id=self._job_id,
            file_name=task.asset.file_name,
            expected_bytes=int(task.asset.size_bytes or 0),
            attempt=max(1, int(task.attempt or 0)),
            max_attempts=int(task.max_attempts),
            started_monotonic=now,
            last_monotonic=now,
            last_progress_emit=now - self._progress_interval,
            last_speed_emit=now - self._speed_interval,
        )
        with self._lock:
            self._tasks[task.task_id] = live
            payload = live.as_payload()
        self._broker.update_live(task.task_id, payload)
        self._publish(
            EventType.TASK_STARTED,
            task,
            {
                **payload,
                "transport": task.asset.access_route.value
                if hasattr(task.asset.access_route, "value")
                else str(task.asset.access_route),
            },
        )

    def on_transfer(self, update: Any) -> None:
        """传输层进度回调：采样、计算速度、更新实时状态。"""
        now = self._monotonic()
        task_id = str(getattr(update, "task_id", "") or "")
        if not task_id:
            return
        with self._lock:
            live = self._tasks.get(task_id)
            if live is None:
                return
            written = int(update.bytes_written)
            if live.start_bytes < 0:
                # 续传时首个回调可能从 start_offset 开始：把它当作基线，
                # 不把已下载前缀算成“本次速度”。
                live.start_bytes = written
                live.last_bytes = written
            elapsed = max(now - live.last_monotonic, 1e-9)
            delta = max(0, written - live.last_bytes)
            instant = delta / elapsed
            live.speed_bps = (
                instant
                if live.speed_bps <= 0
                else _SPEED_ALPHA * instant + (1 - _SPEED_ALPHA) * live.speed_bps
            )
            live.bytes_written = written
            live.last_bytes = written
            live.last_monotonic = now
            live.resumed = bool(getattr(update, "resumed", False))
            total_elapsed = max(now - live.started_monotonic, 1e-9)
            session_bytes = max(0, live.bytes_written - max(0, live.start_bytes))
            live.avg_speed_bps = session_bytes / total_elapsed
            expected = getattr(update, "expected_size", None)
            if expected is not None:
                live.expected_bytes = int(expected)
            payload = live.as_payload()
            self._broker.update_live(task_id, payload)
            emit_progress = (
                now - live.last_progress_emit >= self._progress_interval
                or live.bytes_written >= live.expected_bytes > 0
            )
            emit_speed = now - live.last_speed_emit >= self._speed_interval
            if emit_progress:
                live.last_progress_emit = now
            if emit_speed:
                live.last_speed_emit = now
        if emit_progress:
            self._broker.publish(
                EventType.TASK_PROGRESS,
                task_id=task_id,
                plan_id=live.plan_id,
                job_id=live.job_id,
                source_id=live.source_id,
                request_id=live.request_id,
                payload=payload,
            )
        if emit_speed:
            self._broker.publish(
                EventType.TASK_SPEED_UPDATED,
                task_id=task_id,
                plan_id=live.plan_id,
                job_id=live.job_id,
                source_id=live.source_id,
                request_id=live.request_id,
                payload={
                    "speed_bps": payload["speed_bps"],
                    "avg_speed_bps": payload["avg_speed_bps"],
                    "eta_seconds": payload["eta_seconds"],
                },
            )

    def file_completed(self, task: Any, result: Any) -> None:
        """传输成功、进入校验前。"""
        with self._lock:
            live = self._tasks.get(task.task_id)
            payload = live.as_payload() if live is not None else {}
            if live is not None:
                live.phase = "validation"
        if payload:
            self._broker.update_live(task.task_id, payload)
        self._publish(
            EventType.TASK_FILE_COMPLETED,
            task,
            {
                **payload,
                "bytes_transferred": int(getattr(result, "bytes_transferred", 0) or 0),
                "duration_seconds": float(getattr(result, "duration_seconds", 0.0) or 0.0),
                "transport_id": getattr(result, "transport_id", None),
            },
        )

    def validation_started(self, task: Any) -> None:
        """开始完整性校验（与下载进度严格分开）。"""
        self._publish(EventType.TASK_VALIDATION_STARTED, task, {"phase": "validation"})

    def validation_completed(self, task: Any, report: Any) -> None:
        """校验结束；``status`` 原样透传，不把 UNKNOWN 说成通过。"""
        self._publish(
            EventType.TASK_VALIDATION_COMPLETED,
            task,
            {
                "phase": "validation",
                "status": str(getattr(getattr(report, "status", None), "value", "UNKNOWN")),
                "permits_completion": bool(getattr(report, "permits_completion", False)),
                "failures": list(getattr(report, "failures", ()) or ())[:20],
                "report_id": getattr(report, "report_id", None),
            },
        )

    def task_completed(self, task: Any, record: Any) -> None:
        """任务成功落盘。"""
        self._publish(
            EventType.TASK_COMPLETED,
            task,
            {
                "outcome": str(getattr(getattr(record, "outcome", None), "value", "")),
                "state": str(getattr(getattr(record, "state", None), "value", "COMPLETED")),
                "file_path": getattr(record, "file_path", None),
                "report_id": getattr(record, "report_id", None),
                "bytes_transferred": int(getattr(record, "bytes_transferred", 0) or 0),
                "resumed": bool(getattr(record, "resumed", False)),
            },
        )
        self._finish(task.task_id)

    def task_failed(
        self,
        task: Any,
        *,
        error_code: str,
        error: str,
        retry: bool = False,
        retry_at: str | None = None,
        state: str | None = None,
    ) -> None:
        """任务失败或进入重试等待。"""
        self._publish(
            EventType.TASK_FAILED if not retry else EventType.TASK_RETRY_STARTED,
            task,
            {
                "error_code": error_code,
                "error": error,
                "retry": retry,
                "retry_at": retry_at,
                "state": state,
            },
        )
        if not retry:
            self._finish(task.task_id)
        else:
            with self._lock:
                live = self._tasks.get(task.task_id)
                if live is not None:
                    live.phase = "retry_wait"
                    payload = live.as_payload()
                else:
                    payload = None
            if payload:
                self._broker.update_live(task.task_id, payload)

    def task_quarantined(self, task: Any, *, reason: str, report: Any = None) -> None:
        """文件被隔离（数据问题，不是网络重试）。"""
        self._publish(
            EventType.TASK_FILE_FAILED,
            task,
            {
                "reason": reason[:800],
                "report_id": getattr(report, "report_id", None),
                "status": str(getattr(getattr(report, "status", None), "value", "FAILED")),
            },
        )
        self._finish(task.task_id)

    def task_paused(self, task: Any, *, reason: str = "") -> None:
        """用户暂停（状态事件，立即推送）。"""
        self._publish(EventType.TASK_PAUSED, task, {"reason": reason})

    def task_resumed(self, task: Any, *, reason: str = "") -> None:
        """用户恢复。"""
        self._publish(EventType.TASK_RESUMED, task, {"reason": reason})

    def task_cancelled(self, task: Any, *, reason: str = "") -> None:
        """用户取消。"""
        self._publish(EventType.TASK_CANCELLED, task, {"reason": reason})
        self._finish(task.task_id)

    # -- 数据源事件 ------------------------------------------------------ #
    def source_event(
        self,
        event_type: EventType,
        source_id: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        """发布数据源维度事件（健康、worker、队列、限流、速度）。"""
        self._broker.publish(event_type, source_id=source_id, payload=dict(payload or {}))

    # -- 内部 ------------------------------------------------------------ #
    def _publish(self, event_type: EventType, task: Any, payload: dict[str, Any]) -> None:
        asset = getattr(task, "asset", None)
        self._broker.publish(
            event_type,
            task_id=str(getattr(task, "task_id", "") or "") or None,
            plan_id=getattr(task, "plan_id", None),
            job_id=self._job_id,
            source_id=getattr(asset, "source_id", None) if asset is not None else None,
            request_id=getattr(task, "request_id", None),
            payload=payload,
        )

    def _finish(self, task_id: str) -> None:
        with self._lock:
            self._tasks.pop(task_id, None)
        self._broker.remove_live(task_id)

    def live_task(self, task_id: str) -> dict[str, Any] | None:
        """返回单个任务的实时统计（测试 / 诊断）。"""
        with self._lock:
            live = self._tasks.get(task_id)
            return None if live is None else live.as_payload()

    def source_snapshot(self, source_id: str) -> dict[str, Any]:
        """按数据源聚合当前活跃任务的速度与字节（供 ``source.*`` 事件使用）。"""
        with self._lock:
            tasks = [task for task in self._tasks.values() if task.source_id == source_id]
            return {
                "active_tasks": len(tasks),
                "speed_bps": round(sum(task.speed_bps for task in tasks), 3),
                "bytes_written": sum(task.bytes_written for task in tasks),
                "expected_bytes": sum(task.expected_bytes for task in tasks),
            }
