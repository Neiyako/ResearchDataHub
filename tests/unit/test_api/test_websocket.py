"""WebSocket：刷新/重连后能立即拿到与数据库一致的最新快照。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.progress import EventType


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    context = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )
    return TestClient(create_app(context=context, require_local_key=False))


def test_download_stream_pushes_snapshot(client: TestClient) -> None:
    with client.websocket_connect("/ws/downloads") as websocket:
        frame = websocket.receive_json()
    assert frame["type"] == "snapshot"
    assert "snapshot" in frame
    assert "counts" in frame["snapshot"]
    assert isinstance(frame["tasks"], list)
    assert "power" in frame
    assert "active" in frame["power"]


def test_download_stream_accepts_plan_filter(client: TestClient) -> None:
    with client.websocket_connect("/ws/downloads?plan_id=plan-unknown") as websocket:
        frame = websocket.receive_json()
    assert frame["type"] == "snapshot"
    assert frame["snapshot"]["plan_id"] == "plan-unknown"
    assert frame["snapshot"]["total_tasks"] == 0


def test_reconnect_replays_events_after_sequence(client: TestClient) -> None:
    context = client.app.state.context
    bus = context.progress_bus()
    first = bus.publish(EventType.TASK_STARTED, task_id="task-ws", plan_id="plan-ws")
    second = bus.publish(
        EventType.TASK_PROGRESS,
        task_id="task-ws",
        plan_id="plan-ws",
        payload={"bytes_written": 42, "expected_bytes": 100},
    )
    with client.websocket_connect(f"/ws/downloads?since={first.sequence}") as websocket:
        replay = websocket.receive_json()
        snapshot = websocket.receive_json()
    assert replay["type"] == "events"
    assert snapshot["type"] == "snapshot"
    assert snapshot["seq"] >= second.sequence
    event_ids = [event["event_id"] for event in replay["events"]]
    assert second.event_id in event_ids
    assert first.event_id not in event_ids
    progress = next(
        event for event in replay["events"] if event["event_type"] == "task.progress"
    )
    assert progress["sequence"] > first.sequence
    assert progress["payload"]["bytes_written"] == 42
