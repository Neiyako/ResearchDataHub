"""Agent 自我描述工具：Bootstrap / Manifest / Instructions / Skills / 环境 / 兼容性。

这些工具全部只读，不访问网络，不修改任何状态；它们的职责是让新连接的 Agent
在少量调用内理解 RDH，而不是通读仓库。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from researchdatahub.enablement import service as enablement
from researchdatahub.enablement.runtime import from_context
from researchdatahub.interfaces.mcp.context import McpContext
from researchdatahub.interfaces.mcp.errors import invalid_arguments, not_found_error
from researchdatahub.interfaces.mcp.schemas import (
    AGENT_EMPTY_SCHEMA,
    RDH_AGENT_INSTRUCTIONS_SCHEMA,
    RDH_AGENT_SKILLS_GET_SCHEMA,
    TOOL_NAMES,
    coerce_arguments,
    optional_str,
    require_str,
)

__all__ = [
    "bootstrap",
    "compatibility",
    "environment",
    "health",
    "instructions",
    "manifest",
    "skills_get",
    "skills_list",
]

_INSTRUCTIONS_FIELDS = ("level",)
_SKILL_FIELDS = ("name",)


def _fields(schema: Mapping[str, Any]) -> tuple[str, ...]:
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return ()
    return tuple(str(key) for key in properties)


def bootstrap(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """紧凑初始化包。"""
    args = coerce_arguments("rdh_agent_bootstrap", arguments, _fields(AGENT_EMPTY_SCHEMA))
    assert not args
    return enablement.bootstrap(from_context(context), tool_names=TOOL_NAMES)


def manifest(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """完整自我描述。"""
    args = coerce_arguments("rdh_agent_manifest", arguments, _fields(AGENT_EMPTY_SCHEMA))
    assert not args
    return enablement.manifest(from_context(context), tool_names=TOOL_NAMES)


def instructions(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """权威操作说明。"""
    args = coerce_arguments(
        "rdh_agent_instructions", arguments, _fields(RDH_AGENT_INSTRUCTIONS_SCHEMA)
    )
    level = optional_str(args, "level", default="compact")
    if level not in {"compact", "detailed"}:
        raise invalid_arguments(
            "level must be 'compact' or 'detailed'",
            detail={"field": "level", "received": level},
        )
    return enablement.instructions(from_context(context), level=level)


def skills_list(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Skill 摘要列表。"""
    args = coerce_arguments("rdh_agent_skills_list", arguments, _fields(AGENT_EMPTY_SCHEMA))
    assert not args
    return enablement.skills_list()


def skills_get(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """读取一个 Skill 的正文。"""
    args = coerce_arguments("rdh_agent_skills_get", arguments, _fields(RDH_AGENT_SKILLS_GET_SCHEMA))
    name = require_str(args, "name")
    try:
        return enablement.skill_detail(name)
    except KeyError as exc:
        raise not_found_error("skill", name) from exc


def environment(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """实际运行环境快照。"""
    args = coerce_arguments("rdh_agent_environment", arguments, _fields(AGENT_EMPTY_SCHEMA))
    assert not args
    return enablement.environment(from_context(context))


def compatibility(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """客户端/协议兼容矩阵。"""
    args = coerce_arguments("rdh_agent_compatibility", arguments, _fields(AGENT_EMPTY_SCHEMA))
    assert not args
    return enablement.compatibility()


def health(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """集成就绪度诊断。"""
    args = coerce_arguments("rdh_agent_health", arguments, _fields(AGENT_EMPTY_SCHEMA))
    assert not args
    return enablement.health(from_context(context))
