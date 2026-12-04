"""HTTP 契约：错误信封、密钥不外泄、核心端点形状。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context

SENTINEL = "sk-api-sentinel-987654"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    context = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )
    return TestClient(create_app(context=context, require_local_key=False))


def test_health_and_dashboard(client: TestClient) -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    dashboard = client.get("/api/system/dashboard")
    assert dashboard.status_code == 200
    body = dashboard.json()
    assert "downloads" in body
    assert "storage" in body
    assert body["downloads"]["counts"]["COMPLETED"] >= 0


def test_power_status_reports_keep_awake_state(client: TestClient) -> None:
    response = client.get("/api/system/power")
    assert response.status_code == 200
    body = response.json()
    assert body["active"] is False
    assert body["leases"] == 0
    assert body["status"] in {"idle", "disabled", "unavailable"}
    assert "backend" in body
    assert "supported" in body


def test_provider_key_never_returned(client: TestClient) -> None:
    created = client.post(
        "/api/providers",
        json={
            "provider_id": "demo",
            "label": "Demo",
            "protocol": "openai-compatible",
            "base_url": "https://example.invalid/v1",
            "default_model": "demo-model",
            "api_key": SENTINEL,
        },
    )
    assert created.status_code == 201, created.text
    assert SENTINEL not in created.text
    listed = client.get("/api/providers")
    assert listed.status_code == 200
    assert SENTINEL not in listed.text
    assert listed.json()["providers"][0]["has_secret"] is True


def test_unknown_plan_returns_structured_404(client: TestClient) -> None:
    response = client.get("/api/plans/plan-doesnotexist")
    assert response.status_code == 404
    body = response.json()
    assert "error" in body
    assert body["error"]["code"]


def test_unknown_task_action_returns_404(client: TestClient) -> None:
    response = client.post("/api/downloads/tasks/task-x/explode", json={})
    assert response.status_code == 404


def test_invalid_benchmark_target_is_reported_not_500(client: TestClient) -> None:
    response = client.post(
        "/api/benchmarks",
        json={"target": "not-a-url", "method": "connect", "samples": 1, "timeout": 1},
    )
    # pydantic 长度校验可能先拒绝；两种结果都必须是 4xx 或结构化 FAILED
    assert response.status_code in (422, 201)
    if response.status_code == 201:
        assert response.json()["status"] == "FAILED"


def test_storage_validate_does_not_create(client: TestClient, tmp_path: Path) -> None:
    target = tmp_path / "probe-root"
    response = client.post("/api/storage/validate", json={"path": str(target)})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert not target.exists(), "默认探测不得创建目录"

    created = client.post(
        "/api/storage/validate", json={"path": str(target), "create": True}
    )
    assert created.status_code == 200
    assert created.json()["ok"] is True
    assert target.is_dir()


def test_static_traversal_cannot_escape_dist(client: TestClient, tmp_path: Path) -> None:
    """`%2e%2e` 会在路由层解码成 `..`；必须解析后校验仍在 dist 内。"""
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("TOP-SECRET", encoding="utf-8")
    for path in ("/%2e%2e/%2e%2e/etc/passwd", "/..%2f..%2f..%2fetc/passwd"):
        response = client.get(path)
        assert response.status_code == 200
        assert "TOP-SECRET" not in response.text
        assert "root:" not in response.text


def test_provider_without_temperature_support(client: TestClient) -> None:
    response = client.post(
        "/api/providers",
        json={
            "provider_id": "no-temp",
            "label": "No Temp",
            "protocol": "openai-compatible",
            "base_url": "https://example.invalid/v1",
            "default_model": "m",
            "supports_temperature": False,
            "temperature": 0.7,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["temperature"] is None


def test_sources_reports_config_state(client: TestClient) -> None:
    response = client.get("/api/sources")
    assert response.status_code == 200
    body = response.json()
    assert "ready" in body
    if not body["ready"]:
        assert body["error"], "未就绪时必须给出可读原因"


def test_policy_defaults_do_not_treat_cds_as_default(client: TestClient) -> None:
    body = client.get("/api/sources/policy").json()
    assert body["default_policy"] == "bulk-first"
    assert body["cds_is_default"] is False
    assert body["unknown_is_failure"] is False
