"""把"需求草稿"装配成完整的 :class:`DownloadPlan`。

关键设计：**路线不由 AI 编造**。AI 只产出科学需求（变量/时间/空间/层级/产品），
候选路线由本地路由层提供；选路规则是确定性代码，可审计、可复现。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from researchdatahub.core.models import (
    GridSpec,
    Identifier,
    IntegrityCheckKind,
    NonEmptyStr,
    Priority,
    SpatialExtent,
    TemporalExtent,
    VariableSpec,
    VerticalLevels,
)
from researchdatahub.studio.errors import StudioError
from researchdatahub.studio.models import (
    AITrace,
    AssertionKind,
    DownloadPlan,
    ExecutionSpec,
    PlanAssertion,
    PlanStatus,
    RoutePolicyKind,
    RouteProposal,
    StoragePlan,
    is_cds_source,
)
from researchdatahub.studio.storage_planner import (
    DEFAULT_DATASET_DIR_TEMPLATE,
    DEFAULT_FILE_NAME_TEMPLATE,
    build_storage_plan,
    split_summary,
)

__all__ = [
    "RequirementPayload",
    "RouteSource",
    "assemble_plan",
    "select_route",
]

SplitGranularity = Literal["variable", "variable-year", "variable-month"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class RequirementPayload(_Strict):
    """AI 允许产出的全部字段。任何其它字段都会被拒绝（``extra=forbid``）。"""

    title: NonEmptyStr = Field(max_length=256)
    dataset_id: Identifier
    dataset_version: str | None = Field(default=None, max_length=64)
    product: str | None = Field(default=None, max_length=128)
    product_type: str = Field(default="unspecified", max_length=64)
    time_definition: str = Field(default="utc", max_length=64)
    variables: list[VariableSpec] = Field(min_length=1, max_length=256)
    temporal: TemporalExtent
    spatial: SpatialExtent
    grid: GridSpec = Field(default_factory=GridSpec)
    vertical: VerticalLevels
    split_granularity: SplitGranularity = "variable-year"
    storage_root: str | None = Field(default=None, max_length=1024)
    dataset_dir_template: str = Field(
        default=DEFAULT_DATASET_DIR_TEMPLATE, max_length=256
    )
    file_name_template: str | None = Field(default=None, max_length=256)
    execution: ExecutionSpec = Field(default_factory=ExecutionSpec)
    checks: list[IntegrityCheckKind] = Field(
        default_factory=lambda: [IntegrityCheckKind.SIZE_MATCH, IntegrityCheckKind.CHECKSUM_MATCH]
    )
    policy: RoutePolicyKind = RoutePolicyKind.BULK_FIRST
    assertions: list[PlanAssertion] = Field(default_factory=list, max_length=128)
    assistant_message: str | None = Field(default=None, max_length=8000)


RouteSource = Sequence[RouteProposal]
"""本地路由层给出的候选路线；AI 永远不参与生成它。"""

def _is_cds(route: RouteProposal) -> bool:
    """路线是否来自 CDS 系数据源。"""
    return is_cds_source(route.source_id)


_BULK_TRANSPORTS: frozenset[str] = frozenset({"s3", "globus", "zarr", "ftp"})
_OFFICIAL_TRANSPORTS: frozenset[str] = frozenset({"https", "http", "api", "cds_api"})


def _transport_rank(route: RouteProposal, policy: RoutePolicyKind) -> int:
    """`bulk-first` 与 `official-first` 的实际差别：偏好不同的传输协议族。"""
    transport = route.transport.lower()
    if policy is RoutePolicyKind.BULK_FIRST:
        return 0 if transport in _BULK_TRANSPORTS else 1
    if policy is RoutePolicyKind.OFFICIAL_FIRST:
        return 0 if transport in _OFFICIAL_TRANSPORTS else 1
    return 0


#: 能力优先级：未实现的传输（如 Globus/Zarr）不能靠"批量优先"压过可用的 HTTPS。
_CAPABILITY_RANK: dict[str, int] = {
    "PASS": 4,
    "UNKNOWN": 3,
    "PARTIAL": 2,
    "FAILED": 1,
    "UNSUPPORTED": 0,
    "NOT_IMPLEMENTED": -1,
}


def _rank(route: RouteProposal) -> tuple[int, int, str]:
    qualified = 1 if route.qualification.upper() == "QUALIFIED" else 0
    capability = _CAPABILITY_RANK.get(route.capability_status.upper(), 0)
    return (qualified, capability, route.route_id)


#: 默认科学数据源优先级：NCAR > GEE > CDS。只在资格/能力**相同**的路线之间生效。
_SOURCE_PRIORITY: dict[str, int] = {"ncar": 0, "gee": 1, "cds": 2}


def _source_rank(route: RouteProposal) -> int:
    """来源优先级：NCAR 0、GEE 1、CDS 2，其它来源按 GEE 处理。"""
    return _SOURCE_PRIORITY.get(route.source_id.lower(), 1)


def select_route(
    routes: Sequence[RouteProposal], *, policy: RoutePolicyKind
) -> tuple[RouteProposal, ...]:
    """按策略挑选唯一路线，返回带 ``selected`` 标记的新序列。

    排序规则（确定性、可解释）：

    * 先按**资格 → 能力**排序：不合格的 NCAR 不能压过合格的 CDS（不能为了优先级下错数据）；
    * 资格与能力相同时，按默认来源优先级 **NCAR > GEE > CDS**；
    * ``cds-restricted``：先剔除 CDS 路线；
    * ``bulk-first``（默认）：同等级下偏好批量传输（S3/Globus/Zarr/FTP）；
    * ``official-first``：同等级下偏好官方 API/HTTPS；
    * ``best-qualified``：只按资格、能力与来源优先级；
    * ``user-pinned``：直接使用调用方已标记的路线，未标记即报错。

    Raises
    ------
    StudioError
        没有可选路线，或 ``user-pinned`` 下没有明确指定的路线。
    """
    if not routes:
        raise StudioError(
            "no candidate routes available; run route discovery before building a plan"
        )

    if policy is RoutePolicyKind.USER_PINNED:
        pinned = [route for route in routes if route.selected]
        if len(pinned) != 1:
            raise StudioError(
                "user-pinned policy requires exactly one route marked selected",
                detail={"selected": len(pinned)},
            )
        return tuple(routes)

    eligible = [route for route in routes if not route.selected]
    if policy is RoutePolicyKind.CDS_RESTRICTED:
        eligible = [route for route in eligible if not _is_cds(route)]
        if not eligible:
            raise StudioError(
                "cds-restricted policy left no eligible route",
                detail={"candidates": [route.route_id for route in routes]},
            )

    def _key(route: RouteProposal) -> tuple[int, int, int, int, str]:
        qualified, capability, route_id = _rank(route)
        return (
            -qualified,
            -capability,
            _source_rank(route),
            _transport_rank(route, policy),
            route_id,
        )

    eligible.sort(key=_key)

    chosen = eligible[0]
    return tuple(
        route.model_copy(
            update={
                "selected": route.route_id == chosen.route_id,
                "reason": (
                    "selected by local policy "
                    f"{policy.value}: qualification={route.qualification}, "
                    f"capability={route.capability_status}"
                    if route.route_id == chosen.route_id
                    else "not selected: lower policy rank"
                ),
            }
        )
        for route in routes
    )


def _new_plan_id() -> str:
    return f"plan-{uuid.uuid4().hex[:12]}"


def assemble_plan(
    payload: RequirementPayload,
    *,
    routes: RouteSource,
    storage_root: str,
    plan_id: str | None = None,
    ai_trace: AITrace | None = None,
    now: datetime | None = None,
    free_space_floor_bytes: int = 0,
) -> DownloadPlan:
    """把需求草稿 + 本地候选路线装配成 DRAFT 计划（尚未校验）。

    Raises
    ------
    StudioError
        存储模板非法、路线为空或策略冲突。
    """
    resolved_now = (now or datetime.now(UTC)).astimezone(UTC)
    ranked = select_route(routes, policy=payload.policy)
    storage = build_storage_plan(
        dataset_id=payload.dataset_id,
        variables=payload.variables,
        temporal=payload.temporal,
        spatial=payload.spatial,
        vertical_levels=len(payload.vertical.levels),
        grid_degrees=payload.grid.resolution_degrees
        or payload.spatial.grid_degrees,
        root=payload.storage_root or storage_root,
        dataset_dir_template=payload.dataset_dir_template,
        file_name_template=payload.file_name_template,
        granularity=payload.split_granularity,
        time_definition=payload.time_definition,
        floor_bytes=free_space_floor_bytes,
        level_kind=payload.vertical.kind,
    )
    split = split_summary(storage, granularity=payload.split_granularity).model_copy(
        update={
            "notes": [
                "估算基于 时间点数 × 网格点数 × 层数 × 变量数 × 4 bytes",
                "实际大小以远端响应为准；发现阶段会回填真实字节数",
            ]
        }
    )
    trace = ai_trace or AITrace(generated_at=resolved_now)
    return DownloadPlan(
        plan_id=plan_id or _new_plan_id(),
        version=1,
        status=PlanStatus.DRAFT,
        title=payload.title,
        dataset_id=payload.dataset_id,
        dataset_version=payload.dataset_version,
        product=payload.product,
        product_type=payload.product_type,
        time_definition=payload.time_definition,
        variables=list(payload.variables),
        temporal=payload.temporal,
        spatial=payload.spatial,
        grid=payload.grid,
        vertical=payload.vertical,
        routes=list(ranked),
        split=split,
        storage=storage,
        execution=payload.execution,
        checks=list(payload.checks),
        assertions=list(payload.assertions),
        policy=payload.policy,
        ai_trace=trace,
        created_at=resolved_now,
        updated_at=resolved_now,
    )


def default_storage(root: str) -> StoragePlan:
    """仅用于展示的空存储规划（无目标）。"""
    return StoragePlan(
        root=root,
        dataset_dir_template=DEFAULT_DATASET_DIR_TEMPLATE,
        file_name_template=DEFAULT_FILE_NAME_TEMPLATE,
        targets=[],
        estimated_bytes=0,
    )


def describe_policy_defaults() -> dict[str, object]:
    """供 API/CLI 展示的策略默认值。"""
    return {
        "default_policy": RoutePolicyKind.BULK_FIRST.value,
        "policies": [policy.value for policy in RoutePolicyKind],
        "cds_is_default": False,
        "unknown_is_failure": False,
        "source_priority": ["ncar", "gee", "cds"],
        "source_priority_scope": "只在资格与能力相同的合格路线之间生效；不覆盖资格判定",
    }


def unconfirmed_assertion(topic: str, statement: str, *, kind: AssertionKind) -> PlanAssertion:
    """构造一条断言（便捷函数，供对话层登记模型输出的不确定性）。"""
    return PlanAssertion(topic=topic, statement=statement, kind=kind, evidence=[])


def priority_default() -> Priority:
    """默认优先级（供前端与 CLI 共用）。"""
    return Priority.NORMAL
