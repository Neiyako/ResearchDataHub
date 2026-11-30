"""Agent Enablement 与 Policy 强制的端到端单元测试（MCP 入口）。

这些测试走真实的 ``call_tool`` 分发、真实的 Harness 数据库与本地 HTTP 源，
只替换远端资产；验证的是"外部 Agent 实际看到的行为"。
"""

from __future__ import annotations

import copy
import json

from tests.unit.test_mcp.conftest import REQUEST_DOCUMENT, Harness

from researchdatahub.interfaces.mcp.server import call_tool

DATASET = "era5-pressure-levels"


def _request(document: dict[str, object], start: str, end: str) -> dict[str, object]:
    doc = copy.deepcopy(document)
    assert isinstance(doc["dataset"], dict)
    doc["dataset"]["name"] = DATASET
    doc["temporal"] = {"start": start, "end": end, "frequency": "hourly"}
    doc["variables"] = [{"name": "clwc", "units": "kg kg**-1"}]
    doc["vertical"] = {"levels": [1000], "kind": "pressure"}
    return doc


def test_bootstrap_is_compact_and_contains_no_secrets(harness: Harness) -> None:
    envelope = call_tool(harness.context(), "rdh_agent_bootstrap", {})
    assert envelope["ok"] is True
    data = envelope["data"]
    assert data["versions"]["bootstrap"] == "1"
    assert data["versions"]["rdh"]
    assert "rdh-core" in data["agent"]["skills"]
    assert "rdh-research-intake" in data["agent"]["skills"]
    assert "era5-cloud-water" in data["knowledge"]["profile_ids"]
    assert data["knowledge"]["policy_count"] >= 5
    assert data["agent"]["tool_groups"]["agent"] == 8
    assert "credentials" not in json.dumps(data).lower()


def test_skills_get_and_not_found(harness: Harness) -> None:
    context = harness.context()
    found = call_tool(context, "rdh_agent_skills_get", {"name": "rdh-research-intake"})
    assert found["ok"] is True
    assert "变量别名表" in found["data"]["content"]
    missing = call_tool(context, "rdh_agent_skills_get", {"name": "does-not-exist"})
    assert missing["ok"] is False
    assert missing["error"]["code"] == "not_found"


def test_profile_search_and_research_resolve_reuse_known_values(harness: Harness) -> None:
    context = harness.context()
    search = call_tool(context, "rdh_profile_search", {"query": "ERA5 云水 青藏高原"})
    assert search["ok"] is True
    assert search["data"]["count"] >= 1

    resolved = call_tool(
        context,
        "rdh_research_resolve",
        {
            "text": (
                "ERA5 cloud water over the Tibetan Plateau research region, "
                "May to September, in 2010, 2012, and 2015"
            )
        },
    )
    assert resolved["ok"] is True
    requirement = resolved["data"]["requirement"]
    assert [item["name"] for item in requirement["variables"]] == [
        "clwc",
        "ciwc",
        "crwc",
        "cswc",
    ]
    assert requirement["spatial"]["latitude"] == {"min": 25.0, "max": 40.0}
    assert requirement["spatial"]["longitude"] == {"min": 70.0, "max": 105.0}
    assert requirement["temporal"]["years"] == [2010, 2012, 2015]
    assert requirement["temporal"]["months"] == [5, 6, 7, 8, 9]
    assert "dataset.dataset_version" in {item["field"] for item in resolved["data"]["missing"]}


def test_instructions_and_compatibility_tools(harness: Harness) -> None:
    context = harness.context()
    instructions = call_tool(context, "rdh_agent_instructions", {"level": "compact"})
    assert instructions["ok"] is True
    assert "派发即停" in instructions["data"]["text"]
    compatibility = call_tool(context, "rdh_agent_compatibility", {})
    assert compatibility["ok"] is True
    assert "claude-code" in compatibility["data"]["clients"]


def test_manifest_and_environment_tools(harness: Harness) -> None:
    context = harness.context()
    manifest = call_tool(context, "rdh_agent_manifest", {})
    assert manifest["ok"] is True
    assert manifest["data"]["profiles"]["count"] >= 1
    environment = call_tool(context, "rdh_agent_environment", {})
    assert environment["ok"] is True
    assert environment["data"]["runtime"]["install_mode"] in {
        "worktree",
        "source-checkout",
        "site-packages",
    }


def test_policy_evaluate_reports_hard_violations(harness: Harness) -> None:
    envelope = call_tool(
        harness.context(),
        "rdh_policy_evaluate",
        {
            "source_ids": ["ncar"],
            "dataset_id": DATASET,
            "variables": ["clwc"],
            "level_count": 37,
            "total_window_hours": 24,
            "request_count": 1,
            "concurrency": 8,
            "probe_size": True,
        },
    )
    assert envelope["ok"] is True
    evaluation = envelope["data"]["evaluation"]
    assert evaluation["ok"] is False
    fields = {item["field"] for item in evaluation["violations"]}
    assert {"concurrency", "request_window_hours", "probe_size"} <= fields


def test_create_plan_rejects_policy_violation_without_persisting(harness: Harness) -> None:
    harness.add_source(
        [harness.make_asset(http_path="/data/a.nc", body=b"payload", file_name="a.nc")]
    )
    rejected = call_tool(
        harness.context(),
        "create_execution_plan",
        {"request": _request(REQUEST_DOCUMENT, "2020-01-01", "2020-01-02")},
    )
    assert rejected["ok"] is False
    assert rejected["error"]["code"] == "policy_violation"
    fields = {item["field"] for item in rejected["error"]["detail"]["violations"]}
    assert "request_window_hours" in fields
    with harness.context().repository() as repository:
        assert list(repository.list_tasks(limit=10)) == []


def test_submit_rechecks_policy_before_consuming_token(harness: Harness) -> None:
    harness.add_source(
        [harness.make_asset(http_path="/data/b.nc", body=b"payload", file_name="b.nc")]
    )
    context = harness.context()
    created = call_tool(
        context,
        "create_execution_plan",
        {"request": _request(REQUEST_DOCUMENT, "2020-01-01T00:00:00Z", "2020-01-01T01:00:00Z")},
    )
    assert created["ok"] is True, created
    plan_id = created["data"]["plan_id"]
    token = created["data"]["approval_token"]

    blocked = call_tool(
        context,
        "submit_acquisition",
        {"plan_id": plan_id, "approval_token": token, "max_workers": 8},
    )
    assert blocked["ok"] is False
    assert blocked["error"]["code"] == "policy_violation"

    accepted = call_tool(
        context,
        "submit_acquisition",
        {"plan_id": plan_id, "approval_token": token},
    )
    assert accepted["ok"] is True, accepted
    assert accepted["data"]["submitted"] is True
    assert accepted["data"]["queued_tasks"] >= 1
    assert accepted["data"]["handoff"]["task_ids"]
    assert accepted["data"]["handoff"]["monitor"]["api"] == "/api/downloads/snapshot"
