"""Agent Enablement 的 service 层：MCP / REST / CLI 共用的只读入口。

这里不实现协议细节（信封、HTTP、Typer），只把 :mod:`enablement` 的能力整理成
JSON 友好结构，供三个入口各自包装。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from researchdatahub.enablement.bootstrap import build_bootstrap
from researchdatahub.enablement.compatibility import compatibility_matrix
from researchdatahub.enablement.environment import inspect_environment
from researchdatahub.enablement.instructions import instructions as build_instructions
from researchdatahub.enablement.manifest import build_manifest
from researchdatahub.enablement.runtime import AgentRuntime
from researchdatahub.enablement.skills import get_skill, list_skills
from researchdatahub.policy.registry import load_registry
from researchdatahub.profiles.store import ProfileStore

__all__ = [
    "bootstrap",
    "compatibility",
    "environment",
    "health",
    "instructions",
    "manifest",
    "skill_detail",
    "skills_list",
]


def bootstrap(runtime: AgentRuntime, *, tool_names: Sequence[str] = ()) -> dict[str, Any]:
    """紧凑初始化包。"""
    return build_bootstrap(runtime, tool_names=tool_names)


def manifest(runtime: AgentRuntime, *, tool_names: Sequence[str] = ()) -> dict[str, Any]:
    """完整自我描述。"""
    return build_manifest(runtime, tool_names=tool_names)


def environment(runtime: AgentRuntime) -> dict[str, Any]:
    """环境快照（不联网）。"""
    return {"ok": True, **inspect_environment(runtime)}


def skills_list() -> dict[str, Any]:
    """可用 Skill 的摘要列表（不含正文）。"""
    records = list_skills()
    return {
        "ok": True,
        "count": len(records),
        "skills": [record.summary() for record in records],
    }


def skill_detail(name: str) -> dict[str, Any]:
    """读取一个 Skill 的完整正文。

    Raises
    ------
    KeyError
        名称不存在（入口层翻成 ``not_found``）。
    """
    record = get_skill(name)
    return {
        "ok": True,
        "skill": record.summary(),
        "content": record.content,
        "path": str(record.path),
    }


def compatibility() -> dict[str, Any]:
    """客户端与协议兼容矩阵。"""
    return {"ok": True, **compatibility_matrix()}


def instructions(runtime: AgentRuntime, *, level: str = "compact") -> dict[str, Any]:
    """权威操作说明（附带当前 Policy Registry 指纹）。"""
    registry = load_registry(runtime.home_dir)
    return {"ok": True, **build_instructions(level, policy_version=registry.version)}


def health(runtime: AgentRuntime) -> dict[str, Any]:
    """Agent 集成就绪度与诊断（逐项给 PASS / WARN / FAIL / NOT_RUN）。"""
    environment = inspect_environment(runtime)
    store = ProfileStore(runtime.home_dir)
    profiles, profile_issues = store.load_all()
    policies = load_registry(runtime.home_dir)
    skills = list_skills()

    checks: list[dict[str, Any]] = [
        _check(
            "package",
            "PASS",
            f"{environment['runtime']['package_version']} from "
            f"{environment['runtime']['install_mode']} ({environment['runtime']['package_path']})",
        ),
        _check(
            "database",
            "PASS" if environment["database"]["exists_and_readable"] else "FAIL",
            (
                f"schema={environment['database']['schema_version']} "
                f"path={environment['database']['path']}"
            ),
        ),
        _check(
            "storage",
            "PASS" if environment["storage"]["writable"] else "FAIL",
            f"root={environment['storage']['root']} free={environment['storage']['free_bytes']}",
        ),
        _check(
            "skills",
            "PASS" if skills else "WARN",
            f"{len(skills)} skill(s) discovered",
        ),
        _check(
            "profiles",
            "PASS" if profiles and not profile_issues else "WARN",
            f"{len(profiles)} profile(s), {len(profile_issues)} skipped",
        ),
        _check(
            "policies",
            "PASS" if not policies.issues else "WARN",
            f"{len(policies.policies)} policy(ies), version={policies.version}, "
            f"{len(policies.issues)} skipped",
        ),
        _check(
            "sources",
            "PASS" if environment["sources"] else "WARN",
            f"{len(environment['sources'])} configured",
        ),
        _check(
            "dbas",
            "PASS" if environment["dbas"]["configured"] else "NOT_RUN",
            "configured" if environment["dbas"]["configured"] else "not configured",
        ),
    ]
    failed = any(item["status"] == "FAIL" for item in checks)
    warned = any(item["status"] == "WARN" for item in checks)
    status = "FAIL" if failed else ("WARN" if warned else "PASS")
    ready_for = ["read_only"]
    if not failed and environment["sources"]:
        ready_for.append("acquisition")
    if environment["dbas"]["configured"]:
        ready_for.append("dbas")
    return {
        "ok": not failed,
        "status": status,
        "checks": checks,
        "ready_for": ready_for,
        "warnings": environment["warnings"],
    }


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"check": name, "status": status, "detail": detail}
