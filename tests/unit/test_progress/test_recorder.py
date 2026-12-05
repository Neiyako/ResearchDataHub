"""进度采样器：节流、速度、ETA、实时叠加与终态清理。"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace

from researchdatahub.progress import EventBroker, EventType, ProgressRecorder


@dataclass
class _Asset:
    file_name: str = "e5.1.nc"
    size_bytes: int = 1000
    source_id: str = "ncar"
    access_route: SimpleNamespace = field(default_factory=lambda: SimpleNamespace(value="https"))


@dataclass
class _Task:
    task_id: str = "task-1"
    plan_id: str = "plan-1"
    request_id: str = "req-1"
    attempt: int = 1
    max_attempts: int = 3
    asset: _Asset = field(default_factory=_Asset)


@dataclass
class _Update:
    task_id: str
    bytes_written: int
    expected_size: int | None = 1000
    elapsed_seconds: float = 0.0
    attempt: int = 1
    resumed: bool = False


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _types(broker: EventBroker) -> list[str]:
    events, _ = broker.events_since(0)
    return [event.event_type for event in events]


def test_progress_is_sampled_and_speed_is_consistent() -> None:
    clock = _Clock()
    broker = EventBroker()
    recorder = ProgressRecorder(
        broker,
        job_id="job-1",
        monotonic=clock,
        progress_interval=0.25,
        speed_interval=1.0,
    )
    task = _Task()
    recorder.task_started(task)

    clock.now = 0.01
    recorder.on_transfer(_Update("task-1", 100))
    clock.now = 0.30
    recorder.on_transfer(_Update("task-1", 400))
    clock.now = 0.35
    recorder.on_transfer(_Update("task-1", 500))
    clock.now = 1.20
    recorder.on_transfer(_Update("task-1", 1000))

    events, _ = broker.events_since(0)
    progress = [event for event in events if event.event_type == EventType.TASK_PROGRESS]
    assert len(progress) == 3, "0.25 秒节流 + 完成时强制一条，不能逐 chunk 发"
    last = progress[-1].payload
    assert last["bytes_written"] == 1000
    assert last["fraction"] == 1.0
    assert last["eta_seconds"] == 0.0
    assert last["speed_bps"] > 0
    assert 500 < last["avg_speed_bps"] < 1000
    assert last["source_id"] == "ncar"
    assert last["job_id"] == "job-1"


def test_live_snapshot_is_removed_on_completion() -> None:
    clock = _Clock()
    broker = EventBroker()
    recorder = ProgressRecorder(broker, monotonic=clock, progress_interval=0.01)
    task = _Task()
    recorder.task_started(task)
    clock.now = 0.02
    recorder.on_transfer(_Update("task-1", 250))
    assert broker.live_snapshot()["task-1"]["bytes_written"] == 250

    recorder.validation_started(task)
    recorder.task_completed(
        task,
        SimpleNamespace(
            outcome=SimpleNamespace(value="COMPLETED"),
            state=SimpleNamespace(value="COMPLETED"),
            file_path="/data/raw/e5.1.nc",
            report_id="report-1",
            bytes_transferred=250,
            resumed=False,
        ),
    )
    assert "task-1" not in broker.live_snapshot()
    assert _types(broker)[-1] == EventType.TASK_COMPLETED


def test_resumed_download_does_not_inflate_speed() -> None:
    clock = _Clock()
    broker = EventBroker()
    recorder = ProgressRecorder(
        broker, monotonic=clock, progress_interval=0.01, speed_interval=0.05
    )
    task = _Task(asset=_Asset(size_bytes=1_000_000))
    recorder.task_started(task)
    clock.now = 0.1
    recorder.on_transfer(_Update("task-1", 500_000, expected_size=1_000_000, resumed=True))
    clock.now = 0.2
    recorder.on_transfer(_Update("task-1", 510_000, expected_size=1_000_000, resumed=True))
    live = recorder.live_task("task-1")
    assert live is not None
    assert 80_000 < live["speed_bps"] < 120_000, "续传前缀不能算成本次速度"
    assert 40_000 < live["avg_speed_bps"] < 60_000
    assert live["fraction"] > 0.5


def test_retry_and_quarantine_events_carry_reason() -> None:
    broker = EventBroker()
    recorder = ProgressRecorder(broker)
    task = _Task()
    recorder.task_started(task)
    recorder.task_failed(
        task,
        error_code="http_503",
        error="busy",
        retry=True,
        retry_at="2026-11-29T00:00:00Z",
    )
    recorder.task_failed(task, error_code="checksum_mismatch", error="bad bytes")
    events, _ = broker.events_since(0)
    retry = next(event for event in events if event.event_type == EventType.TASK_RETRY_STARTED)
    failed = next(event for event in events if event.event_type == EventType.TASK_FAILED)
    assert retry.payload["retry"] is True
    assert retry.payload["retry_at"] == "2026-11-29T00:00:00Z"
    assert failed.payload["error_code"] == "checksum_mismatch"
    assert "task-1" not in broker.live_snapshot()
