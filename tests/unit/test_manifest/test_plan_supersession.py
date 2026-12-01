"""重新规划时旧计划必须被标记为 SUPERSEDED（issue #13）。"""

from __future__ import annotations

from tests.conftest import make_asset, make_request
from tests.unit.test_scheduler.support import StaticSource

from researchdatahub.config.models import DefaultsConfig
from researchdatahub.core.state import TaskState
from researchdatahub.planner.service import create_plan
from researchdatahub.scheduler.submission import queue_plan


def _plan(repo, request_id: str):
    return create_plan(
        repo=repo,
        request=make_request(request_id=request_id),
        adapters=[StaticSource("ncar", [make_asset()])],
        config=DefaultsConfig(),
    )


def test_replanning_supersedes_previous_queued_plan(repo) -> None:
    first = _plan(repo, "req-first")
    assert queue_plan(repo, first, via="test") == len(first.tasks)

    second = _plan(repo, "req-second")
    signature = second.extensions.get("planner.signature")
    assert signature
    assert signature == first.extensions.get("planner.signature")
    superseded = repo.supersede_previous_plans(
        signature=str(signature), keep_plan_id=second.plan_id
    )
    assert first.plan_id in superseded
    assert queue_plan(repo, second, via="test") == len(second.tasks)

    for task in first.tasks:
        assert repo.load_task(task.task_id).state is TaskState.SUPERSEDED
    for task in second.tasks:
        assert repo.load_task(task.task_id).state is TaskState.QUEUED

    old_plan = repo.load_plan(first.plan_id)
    assert old_plan.extensions.get("plan.superseded_by") == second.plan_id
    new_plan = repo.load_plan(second.plan_id)
    assert old_plan.plan_id in new_plan.extensions.get("plan.supersedes", [])
