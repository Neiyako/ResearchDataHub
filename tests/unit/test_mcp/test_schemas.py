"""工具 schema 与目录的一致性测试。

这些断言保护的是**外部契约**：``tools/list`` 返回的工具名、``inputSchema`` 形状与
错误码表，都是 Agent 会依赖的东西，不能因为一次重构改变。
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from researchdatahub.interfaces.mcp import schemas
from researchdatahub.interfaces.mcp.schemas.catalog import (
    TOOL_ANNOTATIONS,
    TOOL_CATALOG,
    TOOL_NAMES,
    SideEffect,
    ToolSpec,
    build_tool_list,
    spec_for,
    tool_names_by_side_effect,
)
from researchdatahub.interfaces.mcp.tools import TOOL_HANDLERS

EXPECTED_TOOLS = (
    "search_datasets",
    "inspect_dataset",
    "compare_datasets",
    "get_provider_capabilities",
    "get_environment_requirements",
    "check_environment",
    "validate_environment",
    "validate_request",
    "estimate_acquisition",
    "create_execution_plan",
    "get_execution_plan",
    "submit_acquisition",
    "get_task_status",
    "cancel_task",
    "list_workers",
    "get_route_status",
    "verify_dataset",
    "get_manifest",
    "recall_workspace_memory",
    "remember_workspace_memory",
    "rdh_agent_bootstrap",
    "rdh_agent_manifest",
    "rdh_agent_instructions",
    "rdh_agent_skills_list",
    "rdh_agent_skills_get",
    "rdh_agent_environment",
    "rdh_agent_compatibility",
    "rdh_agent_health",
    "rdh_profile_search",
    "rdh_profile_inspect",
    "rdh_profile_create",
    "rdh_profile_update",
    "rdh_profile_validate",
    "rdh_profile_version",
    "rdh_research_resolve",
    "rdh_research_validate",
    "rdh_research_inspect",
    "rdh_research_update",
    "rdh_policy_list",
    "rdh_policy_inspect",
    "rdh_policy_evaluate",
    "rdh_plan_validate",
)


def test_exactly_the_required_tools() -> None:
    assert TOOL_NAMES == EXPECTED_TOOLS
    assert len(TOOL_NAMES) == 42


def test_every_tool_has_a_handler_and_vice_versa() -> None:
    assert set(TOOL_NAMES) == set(TOOL_HANDLERS)


def test_tool_names_are_unique() -> None:
    assert len(set(TOOL_NAMES)) == len(TOOL_NAMES)


@pytest.mark.parametrize("spec", TOOL_CATALOG, ids=lambda spec: spec.name)
def test_schema_is_a_closed_object(spec: ToolSpec) -> None:
    schema = spec.schema
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    properties = schema.get("properties")
    assert isinstance(properties, dict)
    for name, definition in properties.items():
        assert "description" in definition, f"{spec.name}.{name} lacks a description"
        assert "type" in definition, f"{spec.name}.{name} lacks a type"
    for required in schema.get("required", []):
        assert required in properties


@pytest.mark.parametrize("spec", TOOL_CATALOG, ids=lambda spec: spec.name)
def test_side_effect_flags_are_honest(spec: ToolSpec) -> None:
    """注解与副作用等级不能互相矛盾（真值本身由下一张表逐项锁定）。"""
    annotations = spec.annotations
    assert isinstance(annotations.read_only, bool)
    assert isinstance(annotations.destructive, bool)
    assert isinstance(annotations.idempotent, bool)
    assert isinstance(annotations.open_world, bool)
    if spec.side_effect in (SideEffect.READ_ONLY, SideEffect.COMPUTES):
        assert annotations.read_only is True
    if spec.side_effect is SideEffect.REQUIRES_APPROVAL:
        assert annotations.read_only is False


#: 逐工具锁定四项注解，防止"改一行 side_effect 导致注解静默漂移"。
EXPECTED_ANNOTATIONS: dict[str, tuple[bool, bool, bool, bool]] = {
    # name: (readOnly, destructive, idempotent, openWorld)
    "search_datasets": (True, False, True, False),
    "inspect_dataset": (True, False, True, False),
    "compare_datasets": (True, False, True, False),
    "get_provider_capabilities": (True, False, True, False),
    "get_environment_requirements": (True, False, True, False),
    "check_environment": (True, False, True, True),
    "validate_environment": (True, False, True, True),
    "validate_request": (True, False, True, False),
    "estimate_acquisition": (True, False, False, True),
    "create_execution_plan": (False, False, False, True),
    "get_execution_plan": (True, False, True, False),
    "submit_acquisition": (False, True, True, True),
    "get_task_status": (True, False, True, False),
    "cancel_task": (False, True, True, False),
    "list_workers": (True, False, True, False),
    "get_route_status": (True, False, True, True),
    "verify_dataset": (True, False, True, False),
    "get_manifest": (False, False, True, False),
    "recall_workspace_memory": (True, False, True, False),
    "remember_workspace_memory": (False, False, True, False),
    "rdh_agent_bootstrap": (True, False, True, False),
    "rdh_agent_manifest": (True, False, True, False),
    "rdh_agent_instructions": (True, False, True, False),
    "rdh_agent_skills_list": (True, False, True, False),
    "rdh_agent_skills_get": (True, False, True, False),
    "rdh_agent_environment": (True, False, True, False),
    "rdh_agent_compatibility": (True, False, True, False),
    "rdh_agent_health": (True, False, True, False),
    "rdh_profile_search": (True, False, True, False),
    "rdh_profile_inspect": (True, False, True, False),
    "rdh_profile_create": (False, False, False, False),
    "rdh_profile_update": (False, False, False, False),
    "rdh_profile_validate": (True, False, True, False),
    "rdh_profile_version": (True, False, True, False),
    "rdh_research_resolve": (True, False, True, False),
    "rdh_research_validate": (True, False, True, False),
    "rdh_research_inspect": (True, False, True, False),
    "rdh_research_update": (True, False, True, False),
    "rdh_policy_list": (True, False, True, False),
    "rdh_policy_inspect": (True, False, True, False),
    "rdh_policy_evaluate": (True, False, True, False),
    "rdh_plan_validate": (True, False, False, True),
}


def test_annotation_table_covers_every_tool() -> None:
    assert set(TOOL_ANNOTATIONS) == set(TOOL_NAMES)
    assert set(EXPECTED_ANNOTATIONS) == set(TOOL_NAMES)


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_annotations_match_true_behavior(name: str) -> None:
    annotations = TOOL_ANNOTATIONS[name]
    actual = (
        annotations.read_only,
        annotations.destructive,
        annotations.idempotent,
        annotations.open_world,
    )
    assert actual == EXPECTED_ANNOTATIONS[name], f"{name} annotations drifted: {actual}"


def test_side_effect_partition_covers_every_tool() -> None:
    covered = [name for effect in SideEffect for name in tool_names_by_side_effect(effect)]
    assert sorted(covered) == sorted(TOOL_NAMES)


def test_submit_acquisition_is_the_only_approval_gated_tool() -> None:
    assert tool_names_by_side_effect(SideEffect.REQUIRES_APPROVAL) == ("submit_acquisition",)


def test_submit_acquisition_requires_plan_id_and_token() -> None:
    schema = spec_for("submit_acquisition")
    assert schema is not None
    assert set(schema.schema["required"]) == {"plan_id", "approval_token"}


def test_tools_list_payload_matches_schema() -> None:
    payload = build_tool_list()
    assert len(payload) == 42
    by_name = {item["name"]: item for item in payload}
    assert set(by_name) == set(EXPECTED_TOOLS)
    for item in payload:
        assert item["description"]
        assert item["inputSchema"]["additionalProperties"] is False
        annotations = item["annotations"]
        for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            assert hint in annotations, f"{item['name']} missing {hint}"
            assert isinstance(annotations[hint], bool), f"{item['name']}.{hint} not bool"
    assert by_name["submit_acquisition"]["annotations"]["readOnlyHint"] is False
    assert by_name["search_datasets"]["annotations"]["readOnlyHint"] is True


def test_unknown_tool_lookup_returns_none() -> None:
    assert spec_for("no_such_tool") is None


@pytest.mark.parametrize("name", EXPECTED_TOOLS)
def test_handler_signature_takes_context_and_arguments(name: str) -> None:
    handler = TOOL_HANDLERS[name]
    parameters = list(inspect.signature(handler).parameters.values())
    assert len(parameters) == 2
    assert parameters[0].name == "context"
    assert parameters[1].name == "arguments"


def test_schemas_package_reexports_validation_helpers() -> None:
    for helper in (
        "coerce_arguments",
        "require_str",
        "optional_int",
        "optional_bool",
        "optional_str_list",
        "require_mapping",
    ):
        assert callable(getattr(schemas, helper))


def test_module_level_schema_constants_match_catalog() -> None:
    mapping: dict[str, Any] = {
        "SEARCH_DATASETS_SCHEMA": "search_datasets",
        "INSPECT_DATASET_SCHEMA": "inspect_dataset",
        "COMPARE_DATASETS_SCHEMA": "compare_datasets",
        "GET_PROVIDER_CAPABILITIES_SCHEMA": "get_provider_capabilities",
        "GET_ENVIRONMENT_REQUIREMENTS_SCHEMA": "get_environment_requirements",
        "CHECK_ENVIRONMENT_SCHEMA": "check_environment",
        "VALIDATE_ENVIRONMENT_SCHEMA": "validate_environment",
        "VALIDATE_REQUEST_SCHEMA": "validate_request",
        "ESTIMATE_ACQUISITION_SCHEMA": "estimate_acquisition",
        "CREATE_EXECUTION_PLAN_SCHEMA": "create_execution_plan",
        "GET_EXECUTION_PLAN_SCHEMA": "get_execution_plan",
        "SUBMIT_ACQUISITION_SCHEMA": "submit_acquisition",
        "GET_TASK_STATUS_SCHEMA": "get_task_status",
        "CANCEL_TASK_SCHEMA": "cancel_task",
        "LIST_WORKERS_SCHEMA": "list_workers",
        "GET_ROUTE_STATUS_SCHEMA": "get_route_status",
        "VERIFY_DATASET_SCHEMA": "verify_dataset",
        "GET_MANIFEST_SCHEMA": "get_manifest",
    }
    assert len(mapping) == 18
    for constant_name, tool_name in mapping.items():
        spec = spec_for(tool_name)
        assert spec is not None
        assert getattr(schemas, constant_name) is spec.schema
