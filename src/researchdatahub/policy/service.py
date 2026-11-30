"""Policy 的 service 层：装配、求值与强制。

强制语义
--------
:func:`enforce` 在 `violations` 非空时抛 :class:`PolicyViolationError`，由调用方在
**落库/签发审批/确认/入队之前**调用。抛异常而不是返回布尔，是为了让"忘记检查返回值"
不可能悄悄放过违规计划。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from researchdatahub.core.errors import PolicyViolationError
from researchdatahub.core.models import AcquisitionPlan, DatasetRequest
from researchdatahub.policy.adapters import facts_from_acquisition_plan, facts_from_download_plan
from researchdatahub.policy.engine import PlanFacts, PolicyEngine, PolicyEvaluation
from researchdatahub.policy.registry import PolicyRegistry, load_registry

__all__ = [
    "active_source_counts",
    "build_engine",
    "enforce",
    "evaluate_acquisition_plan",
    "evaluate_download_plan",
    "evaluate_facts",
    "registry_summary",
]


def build_engine(
    storage_root: Path,
    *,
    builtin_dir: Path | None = None,
    clock: datetime | None = None,
) -> PolicyEngine:
    """加载内置 + 用户策略并构造引擎。"""
    return PolicyEngine(load_registry(storage_root, builtin_dir=builtin_dir), clock=clock)


def registry_summary(registry: PolicyRegistry) -> dict[str, Any]:
    """Bootstrap / API 用的策略摘要。"""
    return registry.describe()


def evaluate_facts(
    engine: PolicyEngine,
    facts: PlanFacts,
    *,
    active_counts: dict[str, int] | None = None,
) -> PolicyEvaluation:
    """对任意事实求值。"""
    return engine.evaluate(facts, active_counts=active_counts)


def evaluate_acquisition_plan(
    engine: PolicyEngine,
    plan: AcquisitionPlan,
    *,
    request: DatasetRequest | None = None,
    requested_concurrency: int | None = None,
    probe_size: bool | None = None,
    active_counts: dict[str, int] | None = None,
) -> PolicyEvaluation:
    """对 MCP/CLI 的执行计划求值。"""
    facts = facts_from_acquisition_plan(
        plan,
        request=request,
        requested_concurrency=requested_concurrency,
        probe_size=probe_size,
    )
    return engine.evaluate(facts, active_counts=active_counts)


def evaluate_download_plan(engine: PolicyEngine, plan: Any) -> PolicyEvaluation:
    """对 Studio 的 ``DownloadPlan`` 求值。"""
    return engine.evaluate(facts_from_download_plan(plan))


def active_source_counts(tasks: Any) -> dict[str, int]:
    """统计在途任务数（按数据源）；供聚合限制判断。"""
    counts: dict[str, int] = {}
    for task in tasks:
        source = getattr(getattr(task, "asset", None), "source_id", None)
        if source is None:
            continue
        counts[str(source)] = counts.get(str(source), 0) + 1
    return counts


def enforce(evaluation: PolicyEvaluation) -> None:
    """硬约束违反即抛错（不产生任何副作用）。

    Raises
    ------
    PolicyViolationError
        ``evaluation.violations`` 非空。
    """
    if evaluation.ok:
        return
    raise PolicyViolationError(
        "plan violates active RDH policies",
        violations=[item.as_dict() for item in evaluation.violations],
        policy_version=evaluation.registry_version,
    )
