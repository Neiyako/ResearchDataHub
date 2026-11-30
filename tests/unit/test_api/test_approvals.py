"""Agent 动作审批：模型只能提议，执行必须由用户确认。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchdatahub.api.app import create_app
from researchdatahub.api.approvals import ApprovalStore
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.api.toolbox import TOOL_SPECS, LocalToolbox
from researchdatahub.core.errors import RdhError


def test_approval_store_single_use() -> None:
    store = ApprovalStore()
    approval = store.create("set_proxy", {"mode": "none"}, "关闭代理")
    assert store.pop(approval.approval_id) is not None
    assert store.pop(approval.approval_id) is None


def test_approval_store_rejects_unknown_action() -> None:
    store = ApprovalStore()
    with pytest.raises(ValueError, match="not allowed"):
        store.create("rm_rf", {}, "nope")


def test_approval_store_expires() -> None:
    store = ApprovalStore(ttl_seconds=0.01)
    approval = store.create("set_proxy", {"mode": "none"}, "关闭代理")
    import time

    time.sleep(0.02)
    assert store.pop(approval.approval_id) is None


@pytest.fixture
def context(tmp_path: Path):
    ctx = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )
    ctx.providers.create(
        provider_id="deepseek",
        label="DeepSeek",
        protocol="openai-compatible",
        base_url="https://api.deepseek.com",
        default_model="m",
        api_key="sk-test",
    )
    return ctx


def test_tool_list_exposes_agent_tools() -> None:
    names = {spec.name for spec in TOOL_SPECS}
    assert {
        "get_environment_status",
        "validate_storage_path",
        "probe_network",
        "propose_action",
    } <= names


def test_toolbox_environment_status_has_no_secrets(context) -> None:
    result = LocalToolbox(context).run("get_environment_status", {})
    assert result["ok"] is True
    text = str(result)
    assert "sk-test" not in text


def test_toolbox_validate_storage_path(context, tmp_path: Path) -> None:
    result = LocalToolbox(context).run(
        "validate_storage_path", {"path": str(tmp_path / "data" / "raw")}
    )
    assert result["ok"] is True
    assert "usable" in result["data"]  # type: ignore[operator]


def test_propose_action_requires_existing_plan(context) -> None:
    result = LocalToolbox(context).run(
        "propose_action", {"action": "dispatch_download", "plan_id": "plan-ghost"}
    )
    assert result["ok"] is False


def test_propose_action_unknown_action_is_error(context) -> None:
    with pytest.raises(RdhError):
        LocalToolbox(context)._propose_action({"action": "format_disk"})


def test_confirm_endpoint_sets_default_provider(context) -> None:
    toolbox = LocalToolbox(context)
    proposed = toolbox.run(
        "propose_action", {"action": "set_default_provider", "provider_id": "deepseek"}
    )
    assert proposed["ok"] is True
    approval = proposed["data"]  # type: ignore[index]
    assert approval["requires_confirmation"] is True

    client = TestClient(create_app(context=context, require_local_key=False))
    response = client.post(f"/api/approvals/{approval['approval_id']}/confirm")
    assert response.status_code == 200, response.text
    assert response.json()["provider_id"] == "deepseek"
    assert context.providers.get_default() == "deepseek"

    again = client.post(f"/api/approvals/{approval['approval_id']}/confirm")
    assert again.status_code == 400


def test_confirm_endpoint_sets_proxy(context) -> None:
    toolbox = LocalToolbox(context)
    proposed = toolbox.run(
        "propose_action", {"action": "set_proxy", "mode": "none"}
    )
    approval = proposed["data"]  # type: ignore[index]
    client = TestClient(create_app(context=context, require_local_key=False))
    response = client.post(f"/api/approvals/{approval['approval_id']}/confirm")
    assert response.status_code == 200, response.text
    assert response.json()["proxy"]["mode"] == "none"
    assert response.json()["proxy"]["effective"] is None


def test_unknown_approval_returns_structured_error(context) -> None:
    client = TestClient(create_app(context=context, require_local_key=False))
    response = client.post("/api/approvals/apr-nope/confirm")
    assert response.status_code == 400
    assert response.json()["error"]["code"]
