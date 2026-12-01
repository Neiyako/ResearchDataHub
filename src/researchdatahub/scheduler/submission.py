"""计划入队（共享实现）。

CLI / MCP / API 都需要把 ``PLANNED`` 任务推进到 ``QUEUED``，并在同一科学请求重新规划时
把旧计划标记为 ``SUPERSEDED``。放在调度器包里，避免三处各写一份状态机调用。
"""

from __future__ import annotations

from datetime import UTC, datetime

from researchdatahub.core.models import AcquisitionPlan
from researchdatahub.core.ports import ManifestRepository
from researchdatahub.core.state import TaskState, transition

__all__ = ["queue_plan"]


def queue_plan(
    repo: ManifestRepository,
    plan: AcquisitionPlan,
    *,
    via: str,
    now: datetime | None = None,
) -> int:
    """把计划中的 ``PLANNED`` 任务推进到 ``QUEUED``，返回入队数量。"""
    stamp = now or datetime.now(UTC)
    signature = str(plan.extensions.get("planner.signature") or "")
    if signature:
        repo.supersede_previous_plans(
            signature=signature, keep_plan_id=plan.plan_id, now=stamp
        )
    queued = 0
    for task in plan.tasks:
        current = repo.load_task(task.task_id)
        if current.state is not TaskState.PLANNED:
            continue
        updated = transition(current, TaskState.QUEUED, reason=f"queued via {via}", now=stamp)
        repo.save_task_and_event(
            updated,
            expected_state=current.state,
            event="task_submitted",
            payload={"via": via, "plan_id": plan.plan_id},
        )
        queued += 1
    return queued
