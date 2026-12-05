"""中断/进程退出后失联租约可安全回收（issue #12）。"""

from __future__ import annotations

from datetime import timedelta

from tests.unit.test_scheduler.support import (
    StaticSource,
    make_https_asset,
    new_request,
    serve_bytes,
    utc_now,
)

from researchdatahub.config.models import DefaultsConfig
from researchdatahub.core.state import TaskState
from researchdatahub.planner.service import create_plan
from researchdatahub.scheduler.submission import queue_plan


def _queued_task(repo, server) -> str:
    data = b"lease-task" * 100
    serve_bytes(server, "/lease/file.nc", data)
    asset = make_https_asset(server, path="/lease/file.nc", data=data, file_name="lease.nc")
    plan = create_plan(
        repo=repo,
        request=new_request(request_id="req-lease"),
        adapters=[StaticSource("ncar", [asset])],
        config=DefaultsConfig(),
    )
    queue_plan(repo, plan, via="test")
    return plan.task_ids()[0]


def test_dead_owner_is_reclaimed_even_with_fresh_heartbeat(repo, server) -> None:
    task_id = _queued_task(repo, server)
    claimed = repo.claim_tasks(owner="rdh-worker-host-99999-0", limit=1)
    assert [task.task_id for task in claimed] == [task_id]

    results = repo.release_expired(
        now=utc_now(),
        stale_timeout_seconds=3600,
        lease_seconds=900,
        owner_alive=lambda _owner: False,
    )

    assert [item.new_state for item in results] == ["RETRY_WAIT"]
    recovered = repo.load_task(task_id)
    assert recovered.state is TaskState.RETRY_WAIT
    assert recovered.scheduled_at is not None
    assert recovered.lease_expires_at is None


def test_release_owner_explicitly_requeues_without_waiting(repo, server) -> None:
    task_id = _queued_task(repo, server)
    claimed = repo.claim_tasks(owner="rdh-worker-host-12345-0", limit=1)
    assert claimed[0].state is TaskState.RUNNING

    results = repo.release_owner(
        owner="rdh-worker-host-12345-0", now=utc_now() + timedelta(seconds=1)
    )

    assert [item.new_state for item in results] == ["RETRY_WAIT"]
    released = repo.load_task(task_id)
    assert released.state is TaskState.RETRY_WAIT
    assert released.worker_id is None
    assert released.lease_expires_at is None
    events = [event.event_type for event in repo.list_events(task_id)]
    assert "lease_released" in events
