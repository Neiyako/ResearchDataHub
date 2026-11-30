"""预置数据源状态：只报真实状态，GEE 永远不显示为已连接。"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from researchdatahub.api import source_setup
from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.api.source_setup import SOURCE_PRESETS, preset_status, probe_endpoint


def _preset(source_id: str) -> source_setup.SourcePreset:
    return next(item for item in SOURCE_PRESETS if item.source_id == source_id)


def test_gee_is_not_implemented_and_never_probed() -> None:
    status = preset_status(
        _preset("gee"), configured=True, configured_ids={"ncar", "cds"}, error=None
    )
    assert status["status"] == "NOT_IMPLEMENTED"
    assert status["implemented"] is False


def test_missing_config_marks_source_not_configured() -> None:
    status = preset_status(
        _preset("ncar"), configured=False, configured_ids=set(), error="CDSAPI_KEY missing"
    )
    assert status["status"] == "NOT_CONFIGURED"
    assert "CDSAPI_KEY" in str(status["next_action"])


def test_configured_source_is_configured_not_connected() -> None:
    status = preset_status(
        _preset("ncar"), configured=True, configured_ids={"ncar"}, error=None
    )
    assert status["status"] == "CONFIGURED"
    assert status["connectivity"] is None


def test_probe_reports_reachability_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        source_setup.httpx,
        "get",
        lambda *args, **kwargs: httpx.Response(
            401, request=httpx.Request("GET", "https://x")
        ),
    )
    result = probe_endpoint("https://example.invalid")
    assert result["state"] == "CONNECTED"
    assert result["http_status"] == 401
    assert result["reachable"] is True


def test_probe_reports_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*args: object, **kwargs: object) -> None:
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(source_setup.httpx, "get", _raise)
    result = probe_endpoint("https://example.invalid")
    assert result["state"] == "UNREACHABLE"
    assert result["reason"] == "timeout"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    context = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )
    return TestClient(create_app(context=context, require_local_key=False))


def test_setup_endpoint_lists_three_presets(client: TestClient) -> None:
    response = client.get("/api/sources/setup")
    assert response.status_code == 200
    items = {item["source_id"]: item for item in response.json()["sources"]}
    assert set(items) == {"ncar", "cds", "gee"}
    assert items["gee"]["status"] == "NOT_IMPLEMENTED"


def test_testing_unimplemented_source_does_not_probe(client: TestClient) -> None:
    response = client.post("/api/sources/setup/gee/test")
    assert response.status_code == 200
    assert response.json()["state"] == "NOT_IMPLEMENTED"
    assert response.json()["probed"] is False


def test_unknown_source_returns_structured_error(client: TestClient) -> None:
    response = client.post("/api/sources/setup/ghost/test")
    assert response.status_code == 400
    assert response.json()["error"]["code"]


def test_probe_reports_5xx_as_service_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        source_setup.httpx,
        "get",
        lambda *args, **kwargs: httpx.Response(
            503, request=httpx.Request("GET", "https://x")
        ),
    )
    result = probe_endpoint("https://example.invalid")
    assert result["state"] == "SERVICE_ERROR"
    assert result["http_status"] == 503
