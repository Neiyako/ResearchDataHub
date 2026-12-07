"""DBAS 交接路由：配置持久化、队列可见、错误结构化。"""

from __future__ import annotations

import sys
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


def test_dbas_routes_are_registered(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    for path in (
        "/api/integrations/dbas/status",
        "/api/integrations/dbas/probe",
        "/api/integrations/dbas/settings",
        "/api/integrations/dbas/export/{view_id}",
        "/api/integrations/dbas/send/{view_id}",
        "/api/integrations/dbas/imports",
        "/api/integrations/dbas/imports/{import_id}/retry",
        "/api/integrations/dbas/sync",
        "/api/storage/disks",
        "/api/storage/disks/browse",
        "/api/storage/disks/probe",
        "/api/storage/disks/create-dir",
    ):
        assert path in paths, path


def test_status_reports_disabled_by_default(client: TestClient) -> None:
    response = client.get("/api/integrations/dbas/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["settings"]["enabled"] is False
    assert payload["queue"]["total"] == 0
    assert payload["reachable"] is False


def test_settings_round_trip_without_secrets(client: TestClient, tmp_path: Path) -> None:
    dbas_root = tmp_path / "dbas"
    (dbas_root / "src").mkdir(parents=True)
    response = client.put(
        "/api/integrations/dbas/settings",
        json={
            "enabled": True,
            "python": sys.executable,
            "project_root": str(dbas_root),
            "mode": "copy",
            "auto_import": True,
        },
    )
    assert response.status_code == 200
    saved = response.json()["saved"]
    assert saved["enabled"] is True
    assert saved["mode"] == "copy"
    assert saved["auto_import"] is True
    assert "api_key" not in saved
    assert "password" not in saved
    status = client.get("/api/integrations/dbas/status").json()
    assert status["settings"]["project_root"] == str(dbas_root)


def test_export_unknown_view_returns_structured_error(client: TestClient) -> None:
    response = client.post("/api/integrations/dbas/export/plan-missing", json={})
    assert response.status_code in (400, 404)
    detail = response.json()
    assert "error" in detail or "detail" in detail


def test_dbas_rejects_untrusted_python_and_root(client: TestClient, tmp_path: Path) -> None:
    dbas_root = tmp_path / "dbas"
    (dbas_root / "src").mkdir(parents=True)
    relative_python = client.put(
        "/api/integrations/dbas/settings",
        json={"python": "python3", "project_root": str(dbas_root)},
    )
    assert relative_python.status_code == 400

    outside_python = client.put(
        "/api/integrations/dbas/settings",
        json={"python": "/bin/sh", "project_root": str(dbas_root)},
    )
    assert outside_python.status_code == 400

    relative_root = client.put(
        "/api/integrations/dbas/settings",
        json={"python": sys.executable, "project_root": "relative/dbas"},
    )
    assert relative_root.status_code == 400


def test_dbas_rejects_project_root_inside_storage(client: TestClient, tmp_path: Path) -> None:
    storage_root = tmp_path / "rdh"
    inside = storage_root / "raw" / "dbas"
    inside.mkdir(parents=True)
    response = client.put(
        "/api/integrations/dbas/settings",
        json={"python": sys.executable, "project_root": str(inside)},
    )
    assert response.status_code == 400
    assert "storage" in response.text.lower()


def test_storage_disks_endpoint_returns_real_volumes(client: TestClient) -> None:
    response = client.get("/api/storage/disks")
    assert response.status_code == 200
    payload = response.json()
    assert payload["disks"]
    system = next(disk for disk in payload["disks"] if disk["is_system"])
    assert system["total_bytes"]
    assert system["free_bytes"] is not None
    assert system["mount_point"] == "/"
