"""把不同计划类型翻译成统一的 :class:`PlanFacts`。

MCP/CLI 使用 :class:`~researchdatahub.core.models.AcquisitionPlan`（每个任务带时间片，
窗口可精确判断）；Studio 使用 ``DownloadPlan``（带拆分粒度与执行并发，窗口按粒度推断）。
本模块只读属性，不修改计划；对 Studio 模型使用 duck typing，避免 policy → studio 的反向依赖。
"""

from __future__ import annotations

from typing import Any

from researchdatahub.core.models import AcquisitionPlan, DatasetRequest
from researchdatahub.policy.engine import PlanFacts

__all__ = ["facts_from_acquisition_plan", "facts_from_download_plan"]


def facts_from_acquisition_plan(
    plan: AcquisitionPlan,
    *,
    request: DatasetRequest | None = None,
    requested_concurrency: int | None = None,
    probe_size: bool | None = None,
) -> PlanFacts:
    """从执行计划提取事实（时间窗口优先取每个任务的 ``time_slice``）。"""
    source_ids = tuple(sorted({task.asset.source_id for task in plan.tasks}))
    windows = tuple(
        task.asset.time_slice.end.timestamp() - task.asset.time_slice.start.timestamp()
        for task in plan.tasks
        if task.asset.time_slice is not None
    )
    windows_hours = tuple(hours / 3600.0 for hours in windows)
    dataset_id = (
        request.dataset_id
        if request is not None
        else (plan.tasks[0].asset.dataset_id if plan.tasks else None)
    )
    variables: tuple[str, ...] = ()
    level_count: int | None = None
    total_window_hours: float | None = None
    if request is not None:
        variables = tuple(item.name for item in request.metadata.variables)
        levels = request.metadata.vertical_levels.levels
        level_count = len(levels) if levels else None
        total_window_hours = (
            request.metadata.temporal_coverage.end - request.metadata.temporal_coverage.start
        ).total_seconds() / 3600.0
    return PlanFacts(
        source_ids=source_ids,
        dataset_id=dataset_id,
        dataset_version=request.metadata.data_version if request is not None else None,
        variables=variables,
        level_count=level_count,
        total_window_hours=total_window_hours,
        request_windows_hours=windows_hours,
        request_count=len(plan.tasks),
        concurrency=requested_concurrency,
        probe_size=probe_size,
    )


def facts_from_download_plan(plan: Any) -> PlanFacts:
    """从 Studio ``DownloadPlan`` 提取事实（duck typed，不导入 studio 模型）。"""
    routes = tuple(getattr(plan, "routes", ()) or ())
    selected = tuple(route for route in routes if getattr(route, "selected", False)) or routes
    source_ids = tuple(
        sorted({str(route.source_id) for route in selected if getattr(route, "source_id", None)})
    )
    variables = tuple(str(item.name) for item in getattr(plan, "variables", ()) or ())
    vertical = getattr(plan, "vertical", None)
    levels = tuple(getattr(vertical, "levels", ()) or ()) if vertical is not None else ()
    temporal = getattr(plan, "temporal", None)
    total_hours = None
    if temporal is not None:
        total_hours = (temporal.end - temporal.start).total_seconds() / 3600.0
    split = getattr(plan, "split", None)
    execution = getattr(plan, "execution", None)
    return PlanFacts(
        source_ids=source_ids,
        dataset_id=str(getattr(plan, "dataset_id", "")) or None,
        dataset_version=getattr(plan, "dataset_version", None),
        variables=variables,
        level_count=len(levels) or None,
        total_window_hours=total_hours,
        request_count=int(getattr(split, "request_count", 0)) if split is not None else None,
        concurrency=int(getattr(execution, "workers", 0)) if execution is not None else None,
        per_source_limit=(
            int(getattr(execution, "per_source_limit", 0)) if execution is not None else None
        ),
        split_granularity=getattr(split, "granularity", None) if split is not None else None,
    )
