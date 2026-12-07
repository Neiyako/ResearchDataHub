"""第三轮新增 HTTP 契约：存储设置、数据源隔离状态、AI 诊断工具。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    context = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )
    return TestClient(create_app(context=context, require_local_key=False))


def test_storage_config_separates_state_and_data_root(client: TestClient, tmp_path: Path) -> None:
    body = client.get("/api/storage/config").json()
    assert body["state_root"]
    assert body["default_data_root"] == body["state_root"]
    assert body["custom_data_root"] is None


def test_saving_storage_root_takes_effect(client: TestClient, tmp_path: Path) -> None:
    target = tmp_path / "external"
    target.mkdir()
    response = client.put("/api/storage/settings", json={"default_root": str(target)})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["default_data_root"] == str(target)
    assert "仅对之后确认的新计划生效" in body["note"]

    config = client.get("/api/storage/config").json()
    assert config["default_data_root"] == str(target)
    assert config["state_root"] != str(target)


def test_invalid_storage_root_is_rejected(client: TestClient) -> None:
    response = client.put("/api/storage/settings", json={"default_root": "relative/path"})
    assert response.status_code == 400
    assert response.json()["error"]["code"]


def test_probe_returns_structured_status(client: TestClient, tmp_path: Path) -> None:
    body = client.post("/api/storage/probe", json={"path": str(tmp_path)}).json()
    assert body["status"] == "VALID"
    assert body["writable"] is True
    assert body["free_bytes"] > 0

    missing = client.post("/api/storage/probe", json={"path": "not-absolute"}).json()
    assert missing["status"] == "INVALID_PATH"


def test_browse_and_create_directory(client: TestClient, tmp_path: Path) -> None:
    root = tmp_path / "browse-root"
    root.mkdir()
    (root / "alpha").mkdir()
    listing = client.post("/api/storage/browse", json={"path": str(root)}).json()
    assert [entry["name"] for entry in listing["entries"]] == ["alpha"]

    target = root / "created"
    created = client.post("/api/storage/create-dir", json={"path": str(target)}).json()
    assert created["created"] is True
    assert target.is_dir()


def test_source_status_reports_isolation_fields(client: TestClient) -> None:
    body = client.get("/api/sources/status").json()
    assert "sources" in body
    for item in body["sources"]:
        assert "queue_length" in item
        assert "in_flight" in item
        assert "circuit_open" in item
        assert "paused" in item


def test_source_pause_and_resume(client: TestClient) -> None:
    paused = client.post("/api/sources/cds/pause", json={"paused": True})
    assert paused.status_code == 200
    assert paused.json()["paused"] is True

    status = client.get("/api/sources/status").json()
    cds = next(item for item in status["sources"] if item["source_id"] == "cds")
    assert cds["paused"] is True

    resumed = client.post("/api/sources/cds/resume", json={"paused": False})
    assert resumed.status_code == 200
    status = client.get("/api/sources/status").json()
    cds = next(item for item in status["sources"] if item["source_id"] == "cds")
    assert cds["paused"] is False


def test_toolbox_exposes_diagnostics_tools(client: TestClient) -> None:
    context = client.app.state.context
    from researchdatahub.api.toolbox import LocalToolbox

    toolbox = LocalToolbox(context)
    names = {spec.name for spec in toolbox.specs}
    for required in (
        "list_download_views",
        "get_failed_files",
        "get_source_metrics",
        "get_source_queue_status",
        "diagnose_source_failure",
        "diagnose_slow_download",
        "diagnose_download_integrity",
        "diagnose_storage_failure",
        "diagnose_task_failure",
        "inspect_storage_space",
        "test_all_sources",
    ):
        assert required in names

    unknown = toolbox.run("not_a_tool", {})
    assert unknown["ok"] is False

    storage = toolbox.run("get_storage_status", {})
    assert storage["ok"] is True
    assert storage["data"]["probe"]["status"] in {"VALID", "NOT_EXISTS"}


def test_approval_requires_known_action(client: TestClient, tmp_path: Path) -> None:
    context = client.app.state.context
    from researchdatahub.api.toolbox import LocalToolbox

    toolbox = LocalToolbox(context)
    target = tmp_path / "rdh-test-root"
    target.mkdir()
    result = toolbox.run("propose_action", {"action": "set_storage_root", "path": str(target)})
    # 相对/不存在都可接受，只要不是 500；这里用绝对路径应当生成审批卡片
    assert result["ok"] is True, result
    approval_id = result["data"]["approval_id"]
    confirmed = client.post(f"/api/approvals/{approval_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["action"] == "set_storage_root"


def test_reveal_missing_path_is_reported_not_crash(tmp_path: Path) -> None:
    from researchdatahub.storage.reveal import reveal_in_file_manager

    result = reveal_in_file_manager(tmp_path / "does-not-exist")
    assert result["ok"] is False
    assert "不存在" in str(result["detail"])


def test_reveal_unknown_view_returns_404(client: TestClient) -> None:
    response = client.post("/api/downloads/views/plan-nope/reveal")
    assert response.status_code == 404
