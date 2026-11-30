"""机器可读的 Agent Manifest：RDH 的完整自我描述。

与 Bootstrap 的区别
--------------------
Bootstrap 追求**小**（一次调用、尽量少的 token）；Manifest 追求**全**（工具分组、
Skills 摘要、Profile/Policy 清单、环境、兼容性、工作流）。两者共享同一批数据源，
不维护两套事实。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from researchdatahub.enablement.compatibility import compatibility_matrix
from researchdatahub.enablement.environment import inspect_environment
from researchdatahub.enablement.runtime import AgentRuntime
from researchdatahub.enablement.skills import SKILL_LOADING_GUIDE, list_skills
from researchdatahub.enablement.versions import version_matrix
from researchdatahub.policy.registry import load_registry
from researchdatahub.profiles.store import ProfileStore

__all__ = ["build_manifest", "group_tools", "logical_tool_name"]

_IDENTITY = {
    "name": "ResearchDataHub",
    "purpose": "Agent-native scientific data infrastructure",
    "boundary": (
        "RDH executes downloads independently of any agent; agent lifetime never "
        "controls task lifetime."
    ),
}

_WORKFLOW = (
    "bootstrap",
    "load_relevant_skills",
    "profile_matching",
    "requirement_resolution",
    "dataset_matching",
    "capability_check",
    "acquisition_recommendation",
    "plan_creation",
    "policy_validation",
    "user_approval",
    "dispatch",
    "runtime_handoff",
)

_SECURITY = (
    "never return or request credentials",
    "never expose local services beyond loopback unless explicitly allowed",
    "approval is represented by a real RDH token or confirmed plan state",
    "unknown capabilities are reported as UNKNOWN/NOT_VERIFIED, never as supported",
)


def logical_tool_name(name: str) -> str:
    """``rdh_agent_bootstrap`` → ``rdh.agent.bootstrap``；旧工具名保持不变。"""
    if not name.startswith("rdh_"):
        return name
    return name.replace("_", ".")


def group_tools(tool_names: Sequence[str]) -> dict[str, list[str]]:
    """按功能给工具分组（不依赖具体工具实现）。"""
    groups: dict[str, list[str]] = {}
    for name in sorted(tool_names):
        group = _group_for(name)
        groups.setdefault(group, []).append(name)
    return groups


def _group_for(name: str) -> str:
    prefixes = (
        ("rdh_agent_", "agent"),
        ("rdh_profile_", "profile"),
        ("rdh_policy_", "policy"),
        ("rdh_research_", "research"),
        ("rdh_datasets_", "dataset"),
        ("rdh_acquisition_", "acquisition"),
        ("rdh_plan_", "plan"),
        ("rdh_tasks_", "task"),
        ("rdh_validation_", "validation"),
        ("rdh_dbas_", "dbas"),
    )
    for prefix, group in prefixes:
        if name.startswith(prefix):
            return group
    if name in {
        "search_datasets",
        "inspect_dataset",
        "compare_datasets",
        "get_provider_capabilities",
    }:
        return "dataset"
    if name in {"validate_request", "estimate_acquisition"}:
        return "acquisition"
    if name in {"create_execution_plan", "get_execution_plan", "submit_acquisition"}:
        return "plan"
    if name in {"get_task_status", "cancel_task", "list_workers"}:
        return "task"
    if name in {"verify_dataset", "get_manifest"}:
        return "validation"
    return "other"


def build_manifest(
    runtime: AgentRuntime,
    *,
    tool_names: Sequence[str] = (),
) -> dict[str, Any]:
    """构建完整 Manifest（环境只做本地只读检查，不联网）。"""
    environment = inspect_environment(runtime)
    skills = list_skills()
    profiles, profile_issues = ProfileStore(runtime.home_dir).load_all()
    policies = load_registry(runtime.home_dir)
    groups = group_tools(tool_names)
    return {
        "ok": True,
        "manifest_version": "1",
        "versions": version_matrix(),
        "identity": dict(_IDENTITY),
        "tools": {
            "transport": "mcp-stdio",
            "naming": (
                "MCP tool names use snake_case (rdh_agent_bootstrap); the logical dotted "
                "name is provided per group below for clients that document it that way."
            ),
            "count": len(tool_names),
            "groups": groups,
            "logical_names": {name: logical_tool_name(name) for name in tool_names},
        },
        "skills": {
            "loading_guide": {key: list(value) for key, value in SKILL_LOADING_GUIDE.items()},
            "items": [record.summary() for record in skills],
            "count": len(skills),
        },
        "profiles": {
            "count": len(profiles),
            "ids": sorted({profile.profile_id for profile in profiles}),
            "issues": [issue.as_dict() for issue in profile_issues],
        },
        "policies": policies.describe(),
        "environment": environment,
        "compatibility": compatibility_matrix(),
        "workflow": list(_WORKFLOW),
        "security": list(_SECURITY),
    }
