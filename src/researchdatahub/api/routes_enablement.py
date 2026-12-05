"""Agent Enablement / Profile / Policy / Research 的 REST 入口。

与 MCP 共用同一批 service（``enablement`` / ``profiles`` / ``policy``），不在这里
重复业务判断。Studio 前端可以通过这些端点展示 Agent 集成状态、Profile 证据与
Policy 违规；外部客户端也可以直接用 HTTP 调用（需要本机 API Key）。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query

from researchdatahub.api.context import AppContext
from researchdatahub.api.deps import get_context
from researchdatahub.enablement import service as enablement
from researchdatahub.interfaces.mcp.schemas import TOOL_NAMES
from researchdatahub.policy import (
    PlanFacts,
    build_engine,
    evaluate_download_plan,
    load_registry,
)
from researchdatahub.profiles.matching import resolve_requirement
from researchdatahub.profiles.service import (
    create_profile,
    inspect_profile,
    profile_versions,
    search_profiles,
    update_profile,
    validate_profile,
)
from researchdatahub.profiles.store import ProfileStore

__all__ = ["router"]

router = APIRouter(prefix="/api", tags=["enablement"])

Context = Annotated[AppContext, Depends(get_context)]


# --------------------------------------------------------------------------- #
# Agent
# --------------------------------------------------------------------------- #
@router.get("/agent/bootstrap")
def bootstrap(ctx: Context) -> dict[str, Any]:
    """紧凑初始化包。"""
    return enablement.bootstrap(ctx.agent_runtime(), tool_names=TOOL_NAMES)


@router.get("/agent/manifest")
def manifest(ctx: Context) -> dict[str, Any]:
    """完整 Agent Manifest。"""
    return enablement.manifest(ctx.agent_runtime(), tool_names=TOOL_NAMES)


@router.get("/agent/instructions")
def instructions(
    ctx: Context, level: str = Query("compact", pattern="^(compact|detailed)$")
) -> dict[str, Any]:
    """权威操作说明。"""
    return enablement.instructions(ctx.agent_runtime(), level=level)


@router.get("/agent/skills")
def skills() -> dict[str, Any]:
    """Skill 摘要列表。"""
    return enablement.skills_list()


@router.get("/agent/skills/{name}")
def skill_detail(name: str) -> dict[str, Any]:
    """Skill 正文。"""
    try:
        return enablement.skill_detail(name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"skill {name!r} not found") from exc


@router.get("/agent/environment")
def environment(ctx: Context) -> dict[str, Any]:
    """运行环境快照。"""
    return enablement.environment(ctx.agent_runtime())


@router.get("/agent/compatibility")
def compatibility() -> dict[str, Any]:
    """客户端兼容矩阵。"""
    return enablement.compatibility()


@router.get("/agent/health")
def health(ctx: Context) -> dict[str, Any]:
    """集成就绪度诊断。"""
    return enablement.health(ctx.agent_runtime())


# --------------------------------------------------------------------------- #
# Profiles
# --------------------------------------------------------------------------- #
@router.get("/profiles")
def search_profiles_endpoint(
    ctx: Context,
    q: str | None = Query(None, max_length=512),
    dataset_id: str | None = Query(None, max_length=128),
    variable: str | None = Query(None, max_length=64),
    region: str | None = Query(None, max_length=128),
    limit: int = Query(20, ge=1, le=200),
) -> dict[str, Any]:
    """搜索 Profile。"""
    return search_profiles(
        ProfileStore(ctx.ai_home),
        query=q,
        dataset_id=dataset_id,
        variable=variable,
        region=region,
        limit=limit,
    )


@router.post("/profiles", status_code=201)
def create_profile_endpoint(ctx: Context, body: dict[str, Any]) -> dict[str, Any]:
    """创建 Profile（默认 draft）。"""
    store = ProfileStore(ctx.ai_home)
    profile = create_profile(store, body)
    return {
        "profile": profile.model_dump(mode="json"),
        "path": str(store.user_dir / f"{profile.profile_id}.v{profile.version}.yaml"),
    }


@router.get("/profiles/{profile_id}")
def inspect_profile_endpoint(
    ctx: Context,
    profile_id: str,
    version: int | None = Query(None, ge=1),
) -> dict[str, Any]:
    """读取 Profile 全文与版本历史。"""
    return inspect_profile(ProfileStore(ctx.ai_home), profile_id, version=version)


@router.put("/profiles/{profile_id}")
def update_profile_endpoint(ctx: Context, profile_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """以新版本落库顶层字段补丁。"""
    store = ProfileStore(ctx.ai_home)
    profile = update_profile(
        store,
        profile_id,
        body.get("changes", {}),
        expected_version=body.get("expected_version"),
    )
    return {
        "profile": profile.model_dump(mode="json"),
        "path": str(store.user_dir / f"{profile.profile_id}.v{profile.version}.yaml"),
    }


@router.post("/profiles/{profile_id}/validate")
def validate_profile_endpoint(
    ctx: Context, profile_id: str, version: int | None = Query(None, ge=1)
) -> dict[str, Any]:
    """校验 Profile 与数据源/Policy 的一致性。"""
    store = ProfileStore(ctx.ai_home)
    profile = store.get(profile_id, version=version)
    return validate_profile(
        profile,
        sources_config=ctx.sources_config,
        policy_ids=load_registry(ctx.ai_home).policy_ids(),
    )


@router.get("/profiles/{profile_id}/versions")
def profile_versions_endpoint(ctx: Context, profile_id: str) -> dict[str, Any]:
    """Profile 版本时间线。"""
    return profile_versions(ProfileStore(ctx.ai_home), profile_id)


# --------------------------------------------------------------------------- #
# Policies
# --------------------------------------------------------------------------- #
@router.get("/policies")
def list_policies(
    ctx: Context,
    source: str | None = Query(None, max_length=64),
    dataset: str | None = Query(None, max_length=128),
    scope: str | None = Query(None, max_length=32),
) -> dict[str, Any]:
    """列出有效 Policy。"""
    registry = load_registry(ctx.ai_home)
    items = [
        policy.model_dump(mode="json")
        for policy in registry.policies
        if (source is None or policy.source in (None, source))
        and (dataset is None or policy.dataset in (None, dataset))
        and (scope is None or policy.scope.value == scope)
    ]
    return {
        "registry_version": registry.version,
        "count": len(items),
        "policies": items,
        "issues": [issue.as_dict() for issue in registry.issues],
    }


@router.post("/policies/evaluate")
def evaluate_policy(ctx: Context, body: dict[str, Any]) -> dict[str, Any]:
    """对计划事实求值（不落库）。"""
    facts = PlanFacts(
        source_ids=tuple(body.get("source_ids") or ()),
        dataset_id=body.get("dataset_id"),
        dataset_version=body.get("dataset_version"),
        variables=tuple(body.get("variables") or ()),
        level_count=body.get("level_count"),
        total_window_hours=body.get("total_window_hours"),
        request_count=body.get("request_count"),
        concurrency=body.get("concurrency"),
        per_source_limit=body.get("per_source_limit"),
        split_granularity=body.get("split_granularity"),
        probe_size=body.get("probe_size"),
    )
    evaluation = build_engine(ctx.ai_home).evaluate(facts, active_counts=body.get("active_counts"))
    return {"evaluation": evaluation.as_dict(), "persisted": False}


@router.get("/policies/{policy_id}")
def inspect_policy(
    ctx: Context, policy_id: str, version: int | None = Query(None, ge=1)
) -> dict[str, Any]:
    """读取单条 Policy。"""
    registry = load_registry(ctx.ai_home)
    try:
        policy = registry.get(policy_id, version=version)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"policy {policy_id!r} not found") from exc
    return {"policy": policy.model_dump(mode="json"), "registry_version": registry.version}


@router.get("/plans/{plan_id}/policy")
def evaluate_download_plan_endpoint(ctx: Context, plan_id: str) -> dict[str, Any]:
    """对已保存的 Studio 计划求值（供确认页/前端展示）。"""
    plan = ctx.store.get_plan(plan_id)
    evaluation = evaluate_download_plan(build_engine(ctx.ai_home), plan)
    return {"plan_id": plan_id, "evaluation": evaluation.as_dict()}


# --------------------------------------------------------------------------- #
# Research requirement
# --------------------------------------------------------------------------- #
@router.post("/research/resolve")
def resolve_research(ctx: Context, body: dict[str, Any]) -> dict[str, Any]:
    """解析研究需求（复用 Profile；不落库）。"""
    return resolve_requirement(
        ProfileStore(ctx.ai_home),
        profile_id=body.get("profile_id"),
        profile_version=body.get("profile_version"),
        text=body.get("text"),
        variables=tuple(body.get("variables") or ()) or None,
        overrides=body.get("overrides"),
    )


@router.post("/research/validate")
def validate_research(ctx: Context, body: dict[str, Any]) -> dict[str, Any]:
    """校验解析结果（缺失项/冲突/未验证项）。"""
    result = resolve_research(ctx, body)
    return {
        "ok": bool(result["ok"]) and not result["missing"],
        "status": result["status"],
        "missing": result["missing"],
        "conflicts": result["conflicts"],
        "warnings": result["warnings"],
        "requirement": result["requirement"],
    }
