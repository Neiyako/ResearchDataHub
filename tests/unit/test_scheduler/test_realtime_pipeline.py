"""真实 HTTP 慢速下载 → worker → 事件总线的端到端测试。"""

from __future__ import annotations

from collections.abc import Callable

from tests.unit.test_scheduler.support import (
    create_and_submit,
    make_https_asset,
    new_request,
    serve_bytes,
)
from tests.unit.test_transfer.http_server import TransferTestServer

from researchdatahub.config.models import DefaultsConfig
from researchdatahub.integrity.checker import IntegrityChecker
from researchdatahub.manifest.repository import SqliteManifestRepository
from researchdatahub.progress import EventBroker, EventType, ProgressRecorder
from researchdatahub.scheduler import build_scheduler
from researchdatahub.storage.local import LocalStorageBackend
from researchdatahub.transfer.http import HttpTransportAdapter
from researchdatahub.transfer.retry import RetryPolicy


def test_download_emits_ordered_realtime_events(
    server: TransferTestServer,
    repo: SqliteManifestRepository,
    repo_factory: Callable[[], SqliteManifestRepository],
    config: DefaultsConfig,
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
) -> None:
    payload = b"clwc" * 100_000  # 400 KB，50 个 8 KB chunk
    serve_bytes(
        server,
        "/slow-cloud.nc",
        payload,
        slow_chunk_seconds=0.004,
        send_chunk_bytes=8192,
    )
    asset = make_https_asset(server, path="/slow-cloud.nc", data=payload)
    broker = EventBroker()
    recorder = ProgressRecorder(
        broker,
        job_id="job-realtime",
        progress_interval=0.02,
        speed_interval=0.05,
    )
    transport = HttpTransportAdapter(
        config=config.transfer,
        retry=RetryPolicy(max_attempts=1, backoff_seconds=0.001, backoff_max_seconds=0.002),
        on_progress=recorder.on_transfer,
        trust_env=False,
    )
    scheduler = build_scheduler(
        repo_factory=repo_factory,
        storage=storage,
        integrity=integrity,
        transports=[transport],
        config=config,
        progress=recorder,
        heartbeat_interval_seconds=5,
        lease_seconds=60,
    )
    try:
        create_and_submit(
            scheduler=scheduler,
            repo=repo,
            request=new_request(request_id="req-realtime"),
            assets=[asset],
            config=config,
        )
        scheduler.run(max_workers=1)
    finally:
        transport.close()

    events, gap = broker.events_since(0)
    assert gap is False
    types = [event.event_type for event in events]
    assert types[0] == EventType.TASK_QUEUED
    assert EventType.TASK_STARTED in types
    assert EventType.TASK_PROGRESS in types
    assert EventType.TASK_FILE_COMPLETED in types
    assert EventType.TASK_VALIDATION_STARTED in types
    assert EventType.TASK_VALIDATION_COMPLETED in types
    assert types[-1] == EventType.TASK_COMPLETED
    assert types.index(EventType.TASK_STARTED) < types.index(EventType.TASK_PROGRESS)
    assert types.index(EventType.TASK_VALIDATION_COMPLETED) < types.index(
        EventType.TASK_COMPLETED
    )

    sequences = [event.sequence for event in events]
    assert sequences == sorted(sequences)
    assert len({event.event_id for event in events}) == len(events)

    progress = [event for event in events if event.event_type == EventType.TASK_PROGRESS]
    assert 2 <= len(progress) < 50, "进度必须按时间采样，不能逐 chunk 发事件"
    written = [int(event.payload["bytes_written"]) for event in progress]
    assert written == sorted(written)
    assert written[-1] == len(payload)
    last = progress[-1].payload
    assert last["fraction"] == 1.0
    assert last["speed_bps"] > 0
    assert last["avg_speed_bps"] > 0
    assert last["eta_seconds"] == 0.0
    assert last["source_id"] == "ncar"
    assert last["job_id"] == "job-realtime"
    assert broker.live_snapshot() == {}


def test_slow_download_reports_eta_and_speed(
    server: TransferTestServer,
    repo: SqliteManifestRepository,
    repo_factory: Callable[[], SqliteManifestRepository],
    config: DefaultsConfig,
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
) -> None:
    payload = b"z" * 160_000
    serve_bytes(
        server,
        "/slow-eta.nc",
        payload,
        slow_chunk_seconds=0.01,
        send_chunk_bytes=8192,
    )
    asset = make_https_asset(server, path="/slow-eta.nc", data=payload)
    broker = EventBroker()
    recorder = ProgressRecorder(broker, progress_interval=0.01, speed_interval=0.05)
    transport = HttpTransportAdapter(
        config=config.transfer,
        retry=RetryPolicy(max_attempts=1, backoff_seconds=0.001, backoff_max_seconds=0.002),
        on_progress=recorder.on_transfer,
        trust_env=False,
    )
    scheduler = build_scheduler(
        repo_factory=repo_factory,
        storage=storage,
        integrity=integrity,
        transports=[transport],
        config=config,
        progress=recorder,
        heartbeat_interval_seconds=5,
        lease_seconds=60,
    )
    try:
        create_and_submit(
            scheduler=scheduler,
            repo=repo,
            request=new_request(request_id="req-eta"),
            assets=[asset],
            config=config,
        )
        scheduler.run(max_workers=1)
    finally:
        transport.close()

    events, _ = broker.events_since(0)
    progress = [e for e in events if e.event_type == EventType.TASK_PROGRESS]
    assert progress
    mid = next(
        (
            event.payload
            for event in progress
            if event.payload["eta_seconds"] is not None
            and 0 < int(event.payload["bytes_written"]) < len(payload)
        ),
        None,
    )
    assert mid is not None
    assert mid["eta_seconds"] is not None
    assert mid["eta_seconds"] > 0
    assert mid["speed_bps"] > 0
