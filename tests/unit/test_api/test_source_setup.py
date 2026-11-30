"""预置数据源状态：GEE 已实现，但没有凭据时必须显示「未配置」。"""

from __future__ import annotations

from collections.abc import Callable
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


def test_ncar_probes_gdex_not_legacy_portal() -> None:
    """旧门户 rda.ucar.edu 会返回 503；探测必须指向实际数据/API 主机 GDEX。"""
    assert _preset("ncar").probe_url == "https://gdex.ucar.edu/"


def test_gee_is_implemented_but_unconfigured() -> None:
    status = preset_status(
        _preset("gee"), configured=True, configured_ids={"ncar", "cds"}, error=None
    )
    assert status["status"] == "NOT_CONFIGURED"
    assert status["implemented"] is True


def test_gee_without_credentials_reports_missing_credentials() -> None:
    status = preset_status(
        _preset("gee"),
        configured=True,
        configured_ids={"ncar", "cds", "gee"},
        error=None,
        credentials_ready=False,
    )
    assert status["status"] == "MISSING_CREDENTIALS"
    assert "未配置" in str(status["status_label"])


def test_gee_with_credentials_is_configured_not_connected() -> None:
    status = preset_status(
        _preset("gee"),
        configured=True,
        configured_ids={"ncar", "cds", "gee"},
        error=None,
        credentials_ready=True,
    )
    assert status["status"] == "CONFIGURED"
    assert status["connectivity"] is None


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


def _write_gee_sources(path: Path, *, with_credentials: bool) -> Path:
    credentials = "      service_account_env: GEE_SA_JSON\n" if with_credentials else ""
    path.write_text(
        "sources:\n"
        "  gee:\n"
        "    provider: Google Earth Engine\n"
        "    display_name: GEE\n"
        "    adapter: gee\n"
        "    implemented: true\n"
        "    datasets: [gee-sst]\n"
        "    transports:\n"
        "      - route: gee_export\n"
        "        adapter: gee_export\n"
        "        implemented: true\n"
        "    gee:\n"
        "      project: demo-project\n"
        f"{credentials}"
        "      export_destination: gcs\n"
        "      gcs_bucket: demo-bucket\n"
        "      asset_ids:\n"
        "        gee-sst: ECMWF/ERA5_LAND/HOURLY\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def gee_client_factory(tmp_path: Path) -> Callable[[bool], TestClient]:
    def _make(with_credentials: bool) -> TestClient:
        sources = _write_gee_sources(
            tmp_path / f"sources-{with_credentials}.yaml", with_credentials=with_credentials
        )
        context = build_context(
            AppSettings(
                config_path=Path("configs/defaults.yaml"),
                sources_path=sources,
                storage_root=str(tmp_path / "rdh"),
            )
        )
        return TestClient(create_app(context=context, require_local_key=False))

    return _make


def test_setup_endpoint_lists_three_presets(client: TestClient) -> None:
    response = client.get("/api/sources/setup")
    assert response.status_code == 200
    items = {item["source_id"]: item for item in response.json()["sources"]}
    assert set(items) == {"ncar", "cds", "gee"}
    assert items["gee"]["implemented"] is True
    assert items["gee"]["status"] != "NOT_IMPLEMENTED"


def test_testing_gee_without_credentials_still_probes_connectivity(
    gee_client_factory: Callable[[bool], TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        source_setup.httpx,
        "get",
        lambda *args, **kwargs: httpx.Response(
            401, request=httpx.Request("GET", "https://earthengine.googleapis.com/")
        ),
    )
    response = gee_client_factory(False).post("/api/sources/setup/gee/test")
    assert response.status_code == 200
    payload = response.json()
    assert payload["probed"] is True
    assert payload["state"] == "CONNECTED"
    assert payload["credentials_ready"] is False


def test_gee_setup_status_tracks_credential_references(
    gee_client_factory: Callable[[bool], TestClient],
) -> None:
    without_credentials = {
        item["source_id"]: item
        for item in gee_client_factory(False).get("/api/sources/setup").json()["sources"]
    }
    with_credentials = {
        item["source_id"]: item
        for item in gee_client_factory(True).get("/api/sources/setup").json()["sources"]
    }
    assert without_credentials["gee"]["status"] == "MISSING_CREDENTIALS"
    assert without_credentials["gee"]["implemented"] is True
    assert with_credentials["gee"]["status"] == "CONFIGURED"
    assert with_credentials["gee"]["implemented"] is True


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
