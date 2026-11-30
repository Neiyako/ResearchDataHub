"""Policy Engine：把版本化策略应用到具体计划事实（纯计算，不访问网络/数据库）。

为什么单独一层
--------------
Skills 与 MCP instructions 只能"建议"；Agent 可以不遵守。真正的执行安全必须由
RDH Core 在**落库/确认/提交之前**判定。本模块只依赖 :class:`PlanFacts`，因此 CLI、
MCP、Studio 三条入口可以复用同一份判断，而各自负责把计划翻译成事实。

判断口径
--------
* **硬约束**：违反即 ``violations``，调用方必须阻止副作用；
* **软建议**：只产生 ``advisories``，允许用户知情后覆盖；
* 无法从计划事实推出的约束（例如没有层数、没有时间片）**不猜**：跳过并给出说明。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from researchdatahub.policy.models import Policy
from researchdatahub.policy.registry import PolicyRegistry

__all__ = ["PlanFacts", "PolicyEngine", "PolicyEvaluation", "PolicyViolation"]

_GRANULARITY_HOURS: Final[dict[str, float]] = {
    "hour": 1.0,
    "hourly": 1.0,
    "1h": 1.0,
    "3h": 3.0,
    "6h": 6.0,
    "12h": 12.0,
    "day": 24.0,
    "daily": 24.0,
    "week": 168.0,
    "weekly": 168.0,
    "month": 24.0 * 31,
    "monthly": 24.0 * 31,
    "year": 24.0 * 366,
    "yearly": 24.0 * 366,
    "annual": 24.0 * 366,
}
_HOURS_TOKEN = re.compile(r"(\d+)\s*(?:h|hour|hours)\b", re.IGNORECASE)


@dataclass(frozen=True)
class PlanFacts:
    """一次策略判定所需的最小事实集合（与具体计划类型解耦）。"""

    source_ids: tuple[str, ...] = ()
    dataset_id: str | None = None
    dataset_version: str | None = None
    variables: tuple[str, ...] = ()
    level_count: int | None = None
    total_window_hours: float | None = None
    request_windows_hours: tuple[float, ...] = ()
    request_count: int | None = None
    concurrency: int | None = None
    per_source_limit: int | None = None
    split_granularity: str | None = None
    probe_size: bool | None = None
    project: str | None = None
    storage_target: str | None = None
    task_type: str | None = None

    def source_count(self) -> int:
        """涉及的数据源数量（无源信息时按 1 处理，避免绕过并发判断）。"""
        return max(len(self.source_ids), 1)


@dataclass(frozen=True)
class PolicyViolation:
    """一条硬约束违反（结构稳定，可直接进入错误信封/校验报告）。"""

    policy_id: str
    field: str
    requested: Any
    allowed: Any
    reason: str
    severity: str = "hard"
    source: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """JSON 友好表示。"""
        return {
            "policy_id": self.policy_id,
            "field": self.field,
            "requested": self.requested,
            "allowed": self.allowed,
            "reason": self.reason,
            "severity": self.severity,
            "source": self.source,
        }


@dataclass(frozen=True)
class PolicyEvaluation:
    """一次完整判定结果。"""

    ok: bool
    status: str
    registry_version: str
    violations: tuple[PolicyViolation, ...] = ()
    advisories: tuple[dict[str, Any], ...] = ()
    applied_policies: tuple[dict[str, Any], ...] = ()
    notes: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict[str, Any]:
        """JSON 友好表示。"""
        return {
            "ok": self.ok,
            "status": self.status,
            "registry_version": self.registry_version,
            "violations": [item.as_dict() for item in self.violations],
            "advisories": list(self.advisories),
            "applied_policies": list(self.applied_policies),
            "notes": list(self.notes),
        }


class PolicyEngine:
    """按计划事实求值的一组策略。"""

    def __init__(
        self,
        registry: PolicyRegistry,
        *,
        clock: datetime | None = None,
    ) -> None:
        self._registry = registry
        self._now = clock

    @property
    def registry(self) -> PolicyRegistry:
        """底层注册表（只读）。"""
        return self._registry

    def evaluate(
        self,
        facts: PlanFacts,
        *,
        active_counts: dict[str, int] | None = None,
    ) -> PolicyEvaluation:
        """对事实求值；返回结构化结论（不抛异常）。"""
        moment = self._now or datetime.now(UTC)
        violations: list[PolicyViolation] = []
        advisories: list[dict[str, Any]] = []
        applied: dict[tuple[str, int], dict[str, Any]] = {}
        notes: list[str] = []

        sources = facts.source_ids or (None,)
        for source in sources:
            policies = self._registry.applicable(
                source=source,
                dataset=facts.dataset_id,
                dataset_version=facts.dataset_version,
                project=facts.project,
                storage_target=facts.storage_target,
                task_type=facts.task_type,
                now=moment,
            )
            for policy in policies:
                applied[(policy.policy_id, policy.version)] = {
                    "policy_id": policy.policy_id,
                    "version": policy.version,
                    "scope": policy.scope.value,
                    "title": policy.title,
                }
                violations.extend(
                    _hard_violations(facts, policy, source=source, active_counts=active_counts)
                )
                advisories.extend(_soft_advisories(facts, policy, source=source))

        # 全局硬约束（max_tasks_per_plan / probe_size）与源无关；上面的循环对每个源
        # 都会看到 global 策略，因此这里按 (policy, field) 去重。
        unique: dict[tuple[str | None, str], PolicyViolation] = {}
        for violation in violations:
            unique.setdefault((violation.source, violation.field), violation)
        final_violations = tuple(unique.values())

        unique_advisories: dict[tuple[str, str], dict[str, Any]] = {}
        for advisory in advisories:
            key = (str(advisory.get("policy_id")), str(advisory.get("field")))
            unique_advisories.setdefault(key, advisory)

        status = "policy_violation" if final_violations else "ok"
        return PolicyEvaluation(
            ok=not final_violations,
            status=status,
            registry_version=self._registry.version,
            violations=final_violations,
            advisories=tuple(unique_advisories.values()),
            applied_policies=tuple(applied.values()),
            notes=tuple(notes),
        )


def _hard_violations(
    facts: PlanFacts,
    policy: Policy,
    *,
    source: str | None,
    active_counts: dict[str, int] | None,
) -> list[PolicyViolation]:
    constraints = policy.hard
    found: list[PolicyViolation] = []

    def add(field_name: str, requested: Any, allowed: Any, reason: str) -> None:
        found.append(
            PolicyViolation(
                policy_id=policy.policy_id,
                field=field_name,
                requested=requested,
                allowed=allowed,
                reason=reason,
                source=source,
            )
        )

    if (
        constraints.max_tasks_per_plan is not None
        and facts.request_count is not None
        and facts.request_count > constraints.max_tasks_per_plan
    ):
        add(
            "request_count",
            facts.request_count,
            constraints.max_tasks_per_plan,
            "request count exceeds the active verified policy",
        )

    if constraints.max_concurrency is not None:
        # 单源时直接比较全局 worker 数；多源时只有显式 per_source_limit 可信。
        if (
            facts.source_count() == 1
            and facts.concurrency is not None
            and facts.concurrency > constraints.max_concurrency
        ):
            add(
                "concurrency",
                    facts.concurrency,
                    constraints.max_concurrency,
                    "concurrency limit exceeded for the selected source",
                )
        if facts.per_source_limit is not None and (
            facts.per_source_limit > constraints.max_concurrency
        ):
            add(
                "per_source_limit",
                facts.per_source_limit,
                constraints.max_concurrency,
                "per-source concurrency limit exceeded",
            )

    limit = constraints.max_request_window_hours
    if limit is not None:
        if facts.request_windows_hours:
            oversized = [hours for hours in facts.request_windows_hours if hours > limit]
            if oversized:
                add(
                    "request_window_hours",
                    max(oversized),
                    limit,
                    "at least one request window exceeds the active verified policy",
                )
        elif facts.request_count == 1 and facts.total_window_hours is not None:
            if facts.total_window_hours > limit:
                add(
                    "request_window_hours",
                    facts.total_window_hours,
                    limit,
                    "the single request window exceeds the active verified policy",
                )
        elif facts.total_window_hours is not None and facts.total_window_hours > limit:
            chunk = _granularity_hours(facts.split_granularity)
            if chunk is None or chunk > limit:
                add(
                    "request_window_hours",
                    facts.total_window_hours,
                    limit,
                    "declared split granularity cannot guarantee requests within the "
                    "policy window; split into smaller windows",
                )

    if constraints.max_fields_per_request is not None:
        fields = _fields_per_request(facts)
        if fields is not None and fields > constraints.max_fields_per_request:
            add(
                "fields_per_request",
                fields,
                constraints.max_fields_per_request,
                "estimated fields per request exceed the empirical cost limit",
            )

    if (
        constraints.max_active_tasks_per_source is not None
        and source is not None
        and active_counts is not None
    ):
        active = active_counts.get(source, 0)
        if active >= constraints.max_active_tasks_per_source:
            add(
                "active_tasks_per_source",
                active,
                constraints.max_active_tasks_per_source,
                "the source already has the maximum number of active tasks; "
                "wait for them or split across sources",
            )

    if constraints.probe_size_allowed is False and facts.probe_size:
        add(
            "probe_size",
            True,
            False,
            "size probing is disabled by the active verified policy",
        )

    return [item for item in found if item.severity == "hard"]


def _soft_advisories(
    facts: PlanFacts, policy: Policy, *, source: str | None
) -> list[dict[str, Any]]:
    advisories: list[dict[str, Any]] = []
    soft = policy.soft
    if (
        soft.preferred_source is not None
        and source is not None
        and source != soft.preferred_source
    ):
        advisories.append(
            {
                "policy_id": policy.policy_id,
                "field": "preferred_source",
                    "requested": source,
                    "preferred": soft.preferred_source,
                    "reason": "policy prefers another source; not a hard restriction",
                }
            )
    if (
        soft.recommended_concurrency is not None
        and facts.concurrency is not None
        and facts.concurrency > soft.recommended_concurrency
    ):
        advisories.append(
            {
                "policy_id": policy.policy_id,
                "field": "recommended_concurrency",
                "requested": facts.concurrency,
                "recommended": soft.recommended_concurrency,
                "reason": "above the recommended concurrency; allowed if verified",
            }
        )
    if soft.declared_rate_limit_per_minute is not None:
        advisories.append(
            {
                "policy_id": policy.policy_id,
                "field": "declared_rate_limit_per_minute",
                "value": soft.declared_rate_limit_per_minute,
                "enforced": False,
                "reason": "declared by configuration but not enforced by this engine",
            }
        )
    if soft.probe_head_allowed is False:
        advisories.append(
            {
                "policy_id": policy.policy_id,
                "field": "probe_head_allowed",
                "value": False,
                "enforced": False,
                "reason": "HEAD probing is discouraged; avoid it in normal acquisition",
            }
        )
    return advisories


def _granularity_hours(granularity: str | None) -> float | None:
    """把拆分粒度字符串解释为单请求小时数；无法解释返回 ``None``。"""
    if not granularity:
        return None
    lowered = granularity.strip().lower()
    for token, hours in _GRANULARITY_HOURS.items():
        if token in lowered:
            return hours
    match = _HOURS_TOKEN.search(lowered)
    return float(match.group(1)) if match else None


def _fields_per_request(facts: PlanFacts) -> float | None:
    """估算单请求字段数 = 变量数 × 层数 × 小时数。

    变量数按拆分粒度推断：粒度里含 ``variable`` 说明每个请求只取一个变量
    （或变量被单独拆分）；否则按计划变量总数计。缺少层数/时间/请求数时不猜。
    """
    if facts.level_count is None or not facts.variables:
        return None
    granularity = (facts.split_granularity or "").lower()
    variables = 1 if "variable" in granularity else len(facts.variables)
    if facts.request_windows_hours:
        hours = max(facts.request_windows_hours)
    elif facts.total_window_hours is None:
        return None
    elif facts.request_count and facts.request_count > 1:
        hours = facts.total_window_hours / facts.request_count
    else:
        hours = facts.total_window_hours
    return float(variables * facts.level_count) * hours
