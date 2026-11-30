"""研究需求解析工具：复用 Profile，把自然语言/显式参数变成结构化需求。

这些工具是**无状态**的：``rdh_research_update`` 只是用当前任务的 overrides 重新解析，
不修改 Profile，也不创建计划。真正落库发生在 ``create_execution_plan``。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from researchdatahub.interfaces.mcp.context import McpContext
from researchdatahub.interfaces.mcp.errors import invalid_arguments
from researchdatahub.interfaces.mcp.schemas import (
    RDH_RESEARCH_RESOLVE_SCHEMA,
    RDH_RESEARCH_UPDATE_SCHEMA,
    coerce_arguments,
    optional_int,
    optional_str,
    optional_str_list,
)
from researchdatahub.profiles.matching import resolve_requirement
from researchdatahub.profiles.store import ProfileStore

__all__ = ["inspect", "resolve", "update", "validate"]


def _fields(schema: Mapping[str, Any]) -> tuple[str, ...]:
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return ()
    return tuple(str(key) for key in properties)


def _resolve(context: McpContext, arguments: Mapping[str, Any], *, tool: str) -> dict[str, Any]:
    args = coerce_arguments(tool, arguments, _fields(RDH_RESEARCH_RESOLVE_SCHEMA))
    overrides = args.get("overrides")
    if overrides is not None and not isinstance(overrides, Mapping):
        raise invalid_arguments(
            "overrides must be an object",
            detail={"field": "overrides", "received_type": type(overrides).__name__},
        )
    return resolve_requirement(
        ProfileStore(context.storage_root),
        profile_id=optional_str(args, "profile_id"),
        profile_version=optional_int(args, "profile_version", minimum=1),
        text=optional_str(args, "text"),
        variables=optional_str_list(args, "variables"),
        overrides=overrides,
    )


def resolve(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """解析需求（复用 Profile，缺失项显式列出）。"""
    return _resolve(context, arguments, tool="rdh_research_resolve")


def validate(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """校验解析结果：必填项、冲突与未验证项。"""
    result = _resolve(context, arguments, tool="rdh_research_validate")
    return {
        "ok": bool(result["ok"]) and not result["missing"],
        "status": result["status"],
        "missing": result["missing"],
        "conflicts": result["conflicts"],
        "warnings": result["warnings"],
        "requirement": result["requirement"],
    }


def inspect(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """查看解析结果与候选 Profile 的完整匹配信息。"""
    return _resolve(context, arguments, tool="rdh_research_inspect")


def update(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """用当前任务的 overrides 重新解析（无状态）。"""
    args = coerce_arguments("rdh_research_update", arguments, _fields(RDH_RESEARCH_UPDATE_SCHEMA))
    overrides = args.get("overrides")
    if not isinstance(overrides, Mapping):
        raise invalid_arguments(
            "overrides is required and must be an object",
            detail={"field": "overrides"},
        )
    return resolve_requirement(
        ProfileStore(context.storage_root),
        profile_id=optional_str(args, "profile_id"),
        profile_version=optional_int(args, "profile_version", minimum=1),
        text=optional_str(args, "text"),
        variables=optional_str_list(args, "variables"),
        overrides=overrides,
    )
