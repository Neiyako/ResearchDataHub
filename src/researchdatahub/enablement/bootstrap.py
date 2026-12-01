"""Agent Bootstrap：一次调用给出"够用但不冗长"的初始化包。

设计目标
--------
* **小**：不返回全部 Skill 正文、不返回全部工具 schema、不返回数据库内容；
* **真**：版本、安装形态、数据库 schema、数据源与存储状态都来自实际运行时；
* **可行动**：``next_actions`` 明确下一步该调用哪个工具，而不是让 Agent 猜；
* **不撒谎**：数据库缺失、存储不可写、没有 Profile 都如实进入 ``warnings``。
"""

from __future__ import annotations

import importlib.util
from collections.abc import Sequence
from typing import Any, Final

from researchdatahub.agent.workspace_memory import MEMORY_POLICY, WorkspaceMemoryStore
from researchdatahub.enablement.environment import inspect_environment
from researchdatahub.enablement.manifest import group_tools
from researchdatahub.enablement.runtime import AgentRuntime
from researchdatahub.enablement.skills import list_skills
from researchdatahub.enablement.versions import (
    BOOTSTRAP_VERSION,
    INSTRUCTIONS_VERSION,
    version_matrix,
)
from researchdatahub.policy.registry import load_registry
from researchdatahub.profiles.store import ProfileStore

__all__ = ["build_bootstrap"]

_IDENTITY: Final[dict[str, str]] = {
    "name": "ResearchDataHub",
    "purpose": "Agent-native scientific data infrastructure",
}


def build_bootstrap(
    runtime: AgentRuntime,
    *,
    tool_names: Sequence[str] = (),
) -> dict[str, Any]:
    """构建紧凑初始化包。"""
    environment = inspect_environment(runtime)
    skills = list_skills()
    profiles, profile_issues = ProfileStore(runtime.home_dir).load_all()
    policies = load_registry(runtime.home_dir)
    groups = group_tools(tool_names)
    database_ready = bool(environment["database"]["exists_and_readable"])
    storage_writable = bool(environment["storage"]["writable"])
    task_engine_available = importlib.util.find_spec("researchdatahub.scheduler") is not None

    warnings = list(environment["warnings"])
    if not skills:
        warnings.append("no canonical skills were found; set RDH_SKILLS_DIR or reinstall")
    if not profiles:
        warnings.append("no scientific profiles are available; requirement reuse is limited")
    if profile_issues:
        warnings.append(f"{len(profile_issues)} profile file(s) were skipped; see manifest")
    if policies.issues:
        warnings.append(f"{len(policies.issues)} policy file(s) were skipped; see manifest")

    status = "healthy" if database_ready and storage_writable else "degraded"
    next_actions = _next_actions(
        database_ready=database_ready,
        sources_configured=len(environment["sources"]),
        profiles_available=len(profiles),
        skills_available=len(skills),
    )
    return {
        "ok": True,
        "bootstrap_version": BOOTSTRAP_VERSION,
        "versions": version_matrix(),
        "identity": dict(_IDENTITY),
        "runtime": {
            "status": status,
            "install_mode": environment["runtime"]["install_mode"],
            "package_path": environment["runtime"]["package_path"],
            "package_version": environment["runtime"]["package_version"],
            "python_version": environment["runtime"]["python_version"],
            "task_engine": "available" if task_engine_available else "not_available",
            "task_engine_running": "unknown",
        },
        "agent": {
            "instructions_version": INSTRUCTIONS_VERSION,
            "skills": [record.name for record in skills],
            "skill_count": len(skills),
            "tool_groups": {group: len(items) for group, items in groups.items()},
            "tool_count": len(tool_names),
        },
        "knowledge": {
            "profiles_available": len(profiles),
            "profile_ids": sorted({profile.profile_id for profile in profiles}),
            "policies_version": policies.version,
            "policy_count": len(policies.policies),
            "capabilities_version": version_matrix()["capability_registry"],
        },
        "workspace_memory": {
            "policy": MEMORY_POLICY,
            "path": str(WorkspaceMemoryStore(environment["storage"]["root"]).path),
            "tools": ["recall_workspace_memory", "remember_workspace_memory"],
        },
        "environment": {
            "install_mode": environment["runtime"]["install_mode"],
            "sources_configured": len(environment["sources"]),
            "sources_enabled": sum(1 for item in environment["sources"] if item["enabled"]),
            "storage_root": environment["storage"]["root"],
            "storage_writable": storage_writable,
            "database_ready": database_ready,
            "schema_version": environment["database"]["schema_version"],
            "dbas_configured": environment["dbas"]["configured"],
            "connectivity": environment["connectivity"],
        },
        "warnings": warnings,
        "next_actions": next_actions,
    }


def _next_actions(
    *,
    database_ready: bool,
    sources_configured: int,
    profiles_available: int,
    skills_available: int,
) -> list[dict[str, str]]:
    actions: list[dict[str, str]] = []
    if not database_ready:
        actions.append(
            {
                "action": "initialize_database",
                "command": "rdh db init",
                "reason": "the manifest database is missing or unreadable",
            }
        )
    if sources_configured == 0:
        actions.append(
            {
                "action": "configure_sources",
                "tool": "rdh_agent_environment",
                "reason": "no data sources are configured",
            }
        )
    if skills_available > 0:
        actions.append(
            {
                "action": "read_instructions",
                "tool": "rdh_agent_instructions",
                "reason": "load the authoritative operational rules",
            }
        )
        actions.append(
            {
                "action": "load_relevant_skill",
                "tool": "rdh_agent_skills_list",
                "reason": "pick only the skills required by the current request",
            }
        )
    if profiles_available > 0:
        actions.append(
            {
                "action": "resolve_requirement",
                "tool": "rdh_research_resolve",
                "reason": "reuse known variables, regions and acquisition settings",
            }
        )
    else:
        actions.append(
            {
                "action": "create_profile",
                "tool": "rdh_profile_create",
                "reason": "no reusable scientific profiles exist yet",
            }
        )
    return actions
