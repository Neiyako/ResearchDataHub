"""Scientific Profile 工具：搜索、检视、创建、更新、校验与版本。

Profile 只描述"要什么"；执行硬限制在 Policy Engine。创建/更新默认 draft，
不会因为"刚创建"就被标成 verified。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from researchdatahub.interfaces.mcp.context import McpContext
from researchdatahub.interfaces.mcp.schemas import (
    RDH_PROFILE_CREATE_SCHEMA,
    RDH_PROFILE_INSPECT_SCHEMA,
    RDH_PROFILE_SEARCH_SCHEMA,
    RDH_PROFILE_UPDATE_SCHEMA,
    RDH_PROFILE_VALIDATE_SCHEMA,
    RDH_PROFILE_VERSION_SCHEMA,
    coerce_arguments,
    optional_int,
    optional_str,
    require_mapping,
    require_str,
)
from researchdatahub.policy.registry import load_registry
from researchdatahub.profiles.service import (
    create_profile,
    inspect_profile,
    profile_versions,
    search_profiles,
    update_profile,
    validate_profile,
)
from researchdatahub.profiles.store import ProfileStore

__all__ = [
    "create",
    "inspect",
    "profile_version",
    "search",
    "update",
    "validate",
]


def _fields(schema: Mapping[str, Any]) -> tuple[str, ...]:
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return ()
    return tuple(str(key) for key in properties)


def _store(context: McpContext) -> ProfileStore:
    return ProfileStore(context.storage_root)


def search(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """搜索 Profile。"""
    args = coerce_arguments("rdh_profile_search", arguments, _fields(RDH_PROFILE_SEARCH_SCHEMA))
    limit = optional_int(args, "limit", default=20, minimum=1, maximum=200)
    return search_profiles(
        _store(context),
        query=optional_str(args, "query"),
        dataset_id=optional_str(args, "dataset_id"),
        variable=optional_str(args, "variable"),
        region=optional_str(args, "region"),
        limit=limit if limit is not None else 20,
    )


def inspect(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """读取 Profile 全文与版本历史。"""
    args = coerce_arguments("rdh_profile_inspect", arguments, _fields(RDH_PROFILE_INSPECT_SCHEMA))
    profile_id = require_str(args, "profile_id")
    version = optional_int(args, "version", minimum=1)
    return inspect_profile(_store(context), profile_id, version=version)


def create(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """创建 Profile（新版本、默认 draft）。"""
    args = coerce_arguments("rdh_profile_create", arguments, _fields(RDH_PROFILE_CREATE_SCHEMA))
    payload = require_mapping(args, "profile")
    store = _store(context)
    profile = create_profile(store, payload)
    return {
        "profile": profile.model_dump(mode="json"),
        "path": str(store.user_dir / f"{profile.profile_id}.v{profile.version}.yaml"),
        "persisted": True,
    }


def update(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """以新版本落库顶层字段补丁。"""
    args = coerce_arguments("rdh_profile_update", arguments, _fields(RDH_PROFILE_UPDATE_SCHEMA))
    profile_id = require_str(args, "profile_id")
    changes = require_mapping(args, "changes")
    expected = optional_int(args, "expected_version", minimum=1)
    store = _store(context)
    profile = update_profile(store, profile_id, changes, expected_version=expected)
    return {
        "profile": profile.model_dump(mode="json"),
        "path": str(store.user_dir / f"{profile.profile_id}.v{profile.version}.yaml"),
        "persisted": True,
    }


def validate(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """校验 Profile 与数据源/Policy 的一致性。"""
    args = coerce_arguments("rdh_profile_validate", arguments, _fields(RDH_PROFILE_VALIDATE_SCHEMA))
    profile_id = require_str(args, "profile_id")
    version = optional_int(args, "version", minimum=1)
    store = _store(context)
    profile = store.get(profile_id, version=version)
    return validate_profile(
        profile,
        sources_config=context.sources_config,
        policy_ids=load_registry(context.storage_root).policy_ids(),
    )


def profile_version(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """版本时间线。"""
    args = coerce_arguments("rdh_profile_version", arguments, _fields(RDH_PROFILE_VERSION_SCHEMA))
    profile_id = require_str(args, "profile_id")
    return profile_versions(_store(context), profile_id)
