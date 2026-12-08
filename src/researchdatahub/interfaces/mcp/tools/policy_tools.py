"""Policy 工具：列出、检视与对计划事实求值。

求值工具只计算，不落库、不下载。真正的强制在 ``create_execution_plan`` /
``submit_acquisition`` 与 Studio 的确认链路中；本工具用于让 Agent 在提交前自查。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from researchdatahub.interfaces.mcp.context import McpContext
from researchdatahub.interfaces.mcp.errors import invalid_arguments, not_found_error
from researchdatahub.interfaces.mcp.schemas import (
    RDH_POLICY_EVALUATE_SCHEMA,
    RDH_POLICY_INSPECT_SCHEMA,
    RDH_POLICY_LIST_SCHEMA,
    coerce_arguments,
    optional_bool,
    optional_int,
    optional_str,
    optional_str_list,
    require_str,
)
from researchdatahub.policy import PlanFacts, build_engine, load_registry

__all__ = ["evaluate", "inspect", "list_policies"]


def _fields(schema: Mapping[str, Any]) -> tuple[str, ...]:
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return ()
    return tuple(str(key) for key in properties)


def list_policies(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """列出有效策略（可按 source/dataset/scope 过滤）。"""
    args = coerce_arguments("rdh_policy_list", arguments, _fields(RDH_POLICY_LIST_SCHEMA))
    source = optional_str(args, "source")
    dataset = optional_str(args, "dataset")
    scope = optional_str(args, "scope")
    registry = load_registry(context.storage_root)
    items = []
    for policy in registry.policies:
        if source is not None and policy.source not in (None, source):
            continue
        if dataset is not None and policy.dataset not in (None, dataset):
            continue
        if scope is not None and policy.scope.value != scope:
            continue
        items.append(policy.model_dump(mode="json"))
    return {
        "registry_version": registry.version,
        "count": len(items),
        "policies": items,
        "issues": [issue.as_dict() for issue in registry.issues],
    }


def inspect(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """读取单条策略。"""
    args = coerce_arguments("rdh_policy_inspect", arguments, _fields(RDH_POLICY_INSPECT_SCHEMA))
    policy_id = require_str(args, "policy_id")
    version = optional_int(args, "version", minimum=1)
    registry = load_registry(context.storage_root)
    try:
        policy = registry.get(policy_id, version=version)
    except KeyError as exc:
        raise not_found_error("policy", policy_id) from exc
    return {
        "policy": policy.model_dump(mode="json"),
        "registry_version": registry.version,
    }


def evaluate(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """对计划事实求值。"""
    args = coerce_arguments("rdh_policy_evaluate", arguments, _fields(RDH_POLICY_EVALUATE_SCHEMA))
    active_counts = args.get("active_counts")
    if active_counts is not None and (
        not isinstance(active_counts, Mapping)
        or not all(
            isinstance(value, int) and not isinstance(value, bool) and value >= 0
            for value in active_counts.values()
        )
    ):
        raise invalid_arguments(
            "active_counts must map source id to a non-negative integer",
            detail={"field": "active_counts"},
        )
    window_hours = _number(args, "total_window_hours")
    if window_hours is not None and window_hours <= 0:
        raise invalid_arguments(
            "argument 'total_window_hours' must be > 0",
            detail={"field": "total_window_hours", "minimum_exclusive": 0},
        )
    facts = PlanFacts(
        source_ids=optional_str_list(args, "source_ids") or (),
        dataset_id=optional_str(args, "dataset_id"),
        dataset_version=optional_str(args, "dataset_version"),
        variables=optional_str_list(args, "variables") or (),
        level_count=optional_int(args, "level_count", minimum=1, maximum=512),
        total_window_hours=window_hours,
        request_count=optional_int(args, "request_count", minimum=0, maximum=1_000_000),
        concurrency=optional_int(args, "concurrency", minimum=1, maximum=64),
        per_source_limit=optional_int(args, "per_source_limit", minimum=1, maximum=32),
        split_granularity=optional_str(args, "split_granularity"),
        probe_size=optional_bool(args, "probe_size", default=False),
    )
    engine = build_engine(context.storage_root)
    evaluation = engine.evaluate(
        facts,
        active_counts={str(key): int(value) for key, value in (active_counts or {}).items()},
    )
    return {"evaluation": evaluation.as_dict(), "persisted": False}


def _number(args: Mapping[str, Any], field: str) -> float | None:
    value = args.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise invalid_arguments(
            f"argument {field!r} must be a number",
            detail={"field": field, "received_type": type(value).__name__},
        )
    return float(value)
