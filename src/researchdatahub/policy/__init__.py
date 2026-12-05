"""版本化 Policy Registry 与执行期强制。

Policy 与 Profile 的分工
------------------------
Profile 记录"要什么"（可复用的科学配置）；Policy 记录"必须怎么执行"（步入限流、
请求窗口、成本上限）。Profile 的 ``acquisition_policy_ref`` 指向这里的策略，但
**硬限制只以 Policy 为准**，不因 Profile 的偏好而放宽。
"""

from __future__ import annotations

from researchdatahub.policy.adapters import facts_from_acquisition_plan, facts_from_download_plan
from researchdatahub.policy.engine import PlanFacts, PolicyEngine, PolicyEvaluation, PolicyViolation
from researchdatahub.policy.models import (
    ConstraintSet,
    Policy,
    PolicyEvidence,
    PolicyScope,
    PolicyStatus,
)
from researchdatahub.policy.registry import PolicyIssue, PolicyRegistry, load_registry
from researchdatahub.policy.service import (
    build_engine,
    enforce,
    evaluate_acquisition_plan,
    evaluate_download_plan,
    evaluate_facts,
    registry_summary,
)

__all__ = [
    "ConstraintSet",
    "PlanFacts",
    "Policy",
    "PolicyEngine",
    "PolicyEvaluation",
    "PolicyEvidence",
    "PolicyIssue",
    "PolicyRegistry",
    "PolicyScope",
    "PolicyStatus",
    "PolicyViolation",
    "build_engine",
    "enforce",
    "evaluate_acquisition_plan",
    "evaluate_download_plan",
    "evaluate_facts",
    "facts_from_acquisition_plan",
    "facts_from_download_plan",
    "load_registry",
    "registry_summary",
]
