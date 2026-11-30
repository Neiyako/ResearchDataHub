"""GEE 适配器单元测试：全部使用本地假桥接，不访问真实 Earth Engine。

真实调用（认证、Export 提交、Drive/GCS 产物）在本工作区没有凭据，报告中标 ``NOT_RUN``。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from researchdatahub.config.loader import load_sources
from researchdatahub.config.models import GeeSourceConfig, SourceConfig, SourcesConfig
from researchdatahub.core.errors import SourceNotFoundError, SourceUnavailableError
from researchdatahub.core.models import (
    AccessRoute,
    DatasetMetadata,
    DatasetRequest,
    SpatialExtent,
    TemporalExtent,
    VariableSpec,
)
from researchdatahub.planner.planner import DefaultTaskPlanner
from researchdatahub.sources.gee import (
    GEEAdapter,
    GeeCredentialSource,
    GeeDependencies,
    GeeExportResult,
    GeeExportSpec,
    GeeTaskRef,
    GeeTaskSnapshot,
    GeeTaskState,
    gee_adapter_from_config,
)
from researchdatahub.sources.registry import SourceRegistry

FIXED_NOW = datetime(2026, 1, 1, tzinfo=UTC)


class FakeGeeBridge:
    """本地假桥接：行为完全由测试指定，不触碰 ee / google-auth。"""

    def __init__(
        self,
        *,
        states: list[GeeTaskState] | None = None,
        destination_uris: tuple[str, ...] = (
            "gs://demo-bucket/exports/gee_sst_20240101_20240103_temperature_2m.tif",
        ),
        size_bytes: int | None = 4096,
        error_message: str | None = None,
        probe_result: bool = True,
    ) -> None:
        self.states = list(states or [GeeTaskState.COMPLETED])
        self.destination_uris = destination_uris
        self.size_bytes = size_bytes
        self.error_message = error_message
        self.probe_result = probe_result
        self.submitted: list[GeeExportSpec] = []
        self.polls = 0
        self.probed: list[str] = []

    def submit(self, spec: GeeExportSpec) -> GeeTaskRef:
        self.submitted.append(spec)
        return GeeTaskRef(task_id="task-123", spec=spec)

    def poll(self, remote: GeeTaskRef) -> GeeTaskSnapshot:
        state = self.states[min(self.polls, len(self.states) - 1)]
        self.polls += 1
        return GeeTaskSnapshot(
            task_id=remote.task_id,
            state=state,
            raw_state=state.value,
            observed_at=FIXED_NOW,
            error_message=self.error_message if state is GeeTaskState.FAILED else None,
            destination_uris=self.destination_uris if state is GeeTaskState.COMPLETED else (),
            raw={"state": state.value},
        )

    def result(self, remote: GeeTaskRef) -> GeeExportResult:
        return GeeExportResult(
            task_id=remote.task_id,
            destination_uris=self.destination_uris,
            size_bytes=self.size_bytes,
            content_type="image/tiff",
            checksum_raw=None,
            raw={"state": GeeTaskState.COMPLETED.value},
        )

    def probe(self, asset_id: str) -> bool:
        self.probed.append(asset_id)
        return self.probe_result


def _gee_config(**overrides: Any) -> GeeSourceConfig:
    payload: dict[str, Any] = {
        "project": "demo-project",
        "service_account_file": "/tmp/demo-service-account.json",
        "export_destination": "gcs",
        "gcs_bucket": "demo-bucket",
        "asset_ids": {"gee-sst": "ECMWF/ERA5_LAND/HOURLY"},
        "asset_kinds": {"gee-sst": "image"},
    }
    payload.update(overrides)
    return GeeSourceConfig.model_validate(payload)


def _source_config(gee: GeeSourceConfig | None) -> SourceConfig:
    payload: dict[str, Any] = {
        "provider": "Google Earth Engine",
        "display_name": "Google Earth Engine",
        "adapter": "gee",
        "implemented": True,
        "datasets": ["gee-sst"],
        "transports": [
            {
                "route": "gee_export",
                "adapter": "gee_export",
                "implemented": True,
                "options": {"gee_export.request_timeout_seconds": 12},
            }
        ],
    }
    if gee is not None:
        payload["gee"] = gee.model_dump(mode="json")
    return SourceConfig.model_validate(payload)


def _adapter(
    *,
    gee: GeeSourceConfig | None = None,
    bridge: FakeGeeBridge | None = None,
    dependencies_installed: bool = True,
    **kwargs: Any,
) -> GEEAdapter:
    return GEEAdapter(
        source_id="gee",
        config=_source_config(gee if gee is not None else _gee_config()),
        bridge=bridge if bridge is not None else FakeGeeBridge(),
        dependency_probe=(
            (lambda: GeeDependencies(ee=object())) if dependencies_installed else (lambda: None)
        ),
        clock=lambda: FIXED_NOW,
        sleep=lambda _seconds: None,
        **kwargs,
    )


def _request(dataset_id: str = "gee-sst") -> DatasetRequest:
    return DatasetRequest(
        request_id="req-gee",
        dataset_id=dataset_id,
        metadata=DatasetMetadata(
            product="ERA5-Land hourly",
            product_type="reanalysis",
            variables=[VariableSpec(name="temperature_2m", units="K")],
            temporal_coverage=TemporalExtent(
                start=datetime(2024, 1, 1, tzinfo=UTC),
                end=datetime(2024, 1, 3, tzinfo=UTC),
            ),
            spatial_extent=SpatialExtent(
                west=10.0, south=40.0, east=12.0, north=42.0
            ),
        ),
    )


# --------------------------------------------------------------------------- #
# 请求翻译
# --------------------------------------------------------------------------- #
def test_translate_request_builds_export_spec() -> None:
    spec = _adapter().translate_request(_request())
    assert spec.ee_asset_id == "ECMWF/ERA5_LAND/HOURLY"
    assert spec.bands == ("temperature_2m",)
    assert spec.start_date == "2024-01-01"
    assert spec.end_date == "2024-01-03"
    assert spec.region == (10.0, 40.0, 12.0, 42.0)
    assert spec.destination == "gcs"
    assert spec.gcs_bucket == "demo-bucket"
    assert spec.file_format == "GeoTIFF"
    assert spec.file_name.startswith("gee-sst_20240101_20240103_")


def test_translate_request_applies_explicit_band_names() -> None:
    adapter = _adapter(gee=_gee_config(band_names={"temperature_2m": "temperature_2m_c"}))
    assert adapter.translate_request(_request()).bands == ("temperature_2m_c",)


def test_unknown_dataset_mapping_is_rejected() -> None:
    adapter = _adapter(gee=_gee_config(asset_ids={}))
    with pytest.raises(SourceNotFoundError):
        adapter.translate_request(_request("other"))


def test_image_collection_requires_explicit_reducer() -> None:
    adapter = _adapter(gee=_gee_config(asset_kinds={"gee-sst": "image_collection"}))
    with pytest.raises(SourceUnavailableError) as excinfo:
        adapter.translate_request(_request())
    assert excinfo.value.detail["gee.classification"] == "unsupported_asset_kind"


# --------------------------------------------------------------------------- #
# submit → poll → result
# --------------------------------------------------------------------------- #
def test_discover_assets_submits_polls_and_builds_asset() -> None:
    bridge = FakeGeeBridge(
        states=[GeeTaskState.RUNNING, GeeTaskState.COMPLETED],
        destination_uris=(
            "gs://demo-bucket/exports/gee_sst_20240101_20240103_temperature_2m.tif",
        ),
        size_bytes=4096,
    )
    adapter = _adapter(bridge=bridge)
    assets = adapter.discover_assets(_request())

    assert bridge.polls == 2
    assert len(bridge.submitted) == 1
    asset = assets[0]
    assert asset.access_route is AccessRoute.GEE_EXPORT
    assert asset.origin_uri == (
        "https://storage.googleapis.com/demo-bucket/exports/"
        "gee_sst_20240101_20240103_temperature_2m.tif"
    )
    assert asset.metadata.origin_uri == asset.origin_uri
    assert asset.size_bytes == 4096
    assert asset.file_name == "gee_sst_20240101_20240103_temperature_2m.tif"
    assert asset.metadata.extensions["gee.task_id"] == "task-123"
    assert asset.metadata.extensions["gee.destination"] == "gcs"
    assert asset.metadata.extensions["gee.destination_uris"] == [
        "gs://demo-bucket/exports/gee_sst_20240101_20240103_temperature_2m.tif"
    ]
    assert asset.metadata.extensions["gee.real_call_verified"] is False
    assert asset.time_slice == _request().metadata.temporal_coverage


def test_drive_destination_keeps_reported_uri() -> None:
    bridge = FakeGeeBridge(
        destination_uris=("https://drive.google.com/file/d/drive-file-1/view",),
        size_bytes=512,
    )
    adapter = _adapter(
        gee=_gee_config(export_destination="drive", gcs_bucket=None), bridge=bridge
    )
    asset = adapter.discover_assets(_request())[0]
    assert asset.origin_uri == "https://drive.google.com/file/d/drive-file-1/view"
    assert asset.file_name == "gee-sst_20240101_20240103_temperature_2m.tif"
    assert asset.metadata.extensions["gee.destination"] == "drive"


def test_failed_export_returns_structured_error() -> None:
    bridge = FakeGeeBridge(states=[GeeTaskState.FAILED], error_message="asset not found")
    adapter = _adapter(bridge=bridge)
    with pytest.raises(SourceUnavailableError) as excinfo:
        adapter.discover_assets(_request())
    detail = excinfo.value.detail
    assert detail["gee.classification"] == "export_failed"
    assert detail["gee.remote_error"] == "asset not found"


def test_export_timeout_is_structured() -> None:
    bridge = FakeGeeBridge(states=[GeeTaskState.RUNNING])
    adapter = _adapter(bridge=bridge, request_timeout_seconds=0.0)
    with pytest.raises(SourceUnavailableError) as excinfo:
        adapter.discover_assets(_request())
    assert excinfo.value.detail["gee.classification"] == "timeout"


def test_unknown_export_state_is_not_success() -> None:
    bridge = FakeGeeBridge(states=[GeeTaskState.UNKNOWN])
    adapter = _adapter(bridge=bridge)
    with pytest.raises(SourceUnavailableError) as excinfo:
        adapter.discover_assets(_request())
    assert excinfo.value.detail["gee.classification"] == "invalid_response"


def test_unknown_artifact_size_is_not_recorded_as_zero() -> None:
    bridge = FakeGeeBridge(size_bytes=None)
    adapter = _adapter(bridge=bridge)
    with pytest.raises(SourceUnavailableError) as excinfo:
        adapter.discover_assets(_request())
    assert excinfo.value.detail["gee.classification"] == "artifact_size_unknown"


# --------------------------------------------------------------------------- #
# 认证 / 依赖 / 能力分级
# --------------------------------------------------------------------------- #
def test_missing_credentials_are_structured_and_do_not_call_bridge() -> None:
    bridge = FakeGeeBridge()
    adapter = _adapter(gee=_gee_config(service_account_file=None), bridge=bridge)
    capabilities = adapter.capabilities()
    assert capabilities.available is False
    assert any("service_account" in item for item in capabilities.missing_credentials)
    with pytest.raises(SourceUnavailableError) as excinfo:
        adapter.discover_assets(_request())
    assert excinfo.value.detail["gee.classification"] == "missing_credentials"
    assert bridge.submitted == []


def test_missing_project_is_structured() -> None:
    adapter = _adapter(gee=_gee_config(project=None))
    with pytest.raises(SourceUnavailableError) as excinfo:
        adapter.discover_assets(_request())
    assert excinfo.value.detail["gee.classification"] == "missing_project"


def test_missing_dependency_is_structured() -> None:
    bridge = FakeGeeBridge()
    adapter = _adapter(bridge=bridge, dependencies_installed=False)
    capabilities = adapter.capabilities()
    assert capabilities.missing_dependencies == ("earthengine-api",)
    with pytest.raises(SourceUnavailableError) as excinfo:
        adapter.discover_assets(_request())
    assert excinfo.value.detail["gee.classification"] == "missing_dependency"
    assert bridge.submitted == []


def test_capabilities_do_not_claim_verified_remote_behaviour() -> None:
    capabilities = _adapter().capabilities()
    assert capabilities.available is True
    assert capabilities.verified == ()
    assert any("NOT_RUN" in item for item in capabilities.unverified)
    assert capabilities.routes == ("gee_export",)


def test_health_check_without_credentials_is_false_without_probing() -> None:
    bridge = FakeGeeBridge()
    adapter = _adapter(gee=_gee_config(service_account_file=None), bridge=bridge)
    assert adapter.health_check() is False
    assert bridge.probed == []


def test_health_check_uses_bridge_probe() -> None:
    bridge = FakeGeeBridge(probe_result=True)
    adapter = _adapter(bridge=bridge)
    assert adapter.health_check() is True
    assert bridge.probed == ["ECMWF/ERA5_LAND/HOURLY"]


def test_describe_uses_configured_project_and_asset() -> None:
    metadata = _adapter().describe()
    assert metadata.access_route is AccessRoute.GEE_EXPORT
    assert metadata.dataset_id == "ECMWF/ERA5_LAND/HOURLY"
    assert metadata.extensions["gee.project"] == "demo-project"


def test_validate_configuration_reports_missing_reducer() -> None:
    adapter = _adapter(gee=_gee_config(asset_kinds={"gee-sst": "image_collection"}))
    issues = adapter.validate_configuration()
    assert any("collection_reducer" in issue for issue in issues)


# --------------------------------------------------------------------------- #
# 配置与凭据引用
# --------------------------------------------------------------------------- #
def test_adapter_from_config_reads_transport_timeout() -> None:
    adapter = gee_adapter_from_config("gee", _source_config(_gee_config()))
    assert isinstance(adapter, GEEAdapter)
    assert adapter.request_timeout_seconds == 12.0
    assert adapter.supported_routes == {"gee_export"}


def test_registry_builds_gee_without_importing_ee() -> None:
    sources = SourcesConfig.model_validate(
        {"sources": {"gee": _source_config(_gee_config()).model_dump(mode="json")}}
    )
    registry = SourceRegistry.with_defaults().build(sources)
    assert registry.get("gee").adapter_id == "gee"
    registry.close()


def test_planner_preserves_completed_gee_result_uri() -> None:
    bridge = FakeGeeBridge(
        destination_uris=(
            "gs://demo-bucket/exports/gee_sst_20240101_20240103_temperature_2m.tif",
        ),
        size_bytes=4096,
    )
    adapter = _adapter(bridge=bridge)
    plan = DefaultTaskPlanner().plan(_request(), [adapter])
    assert len(plan.tasks) == 1
    task = plan.tasks[0]
    assert task.asset.access_route is AccessRoute.GEE_EXPORT
    assert task.asset.origin_uri.startswith("https://storage.googleapis.com/")
    assert task.asset.size_bytes == 4096


def test_gee_config_requires_bucket_for_gcs() -> None:
    with pytest.raises(ValidationError):
        GeeSourceConfig.model_validate({"project": "p", "export_destination": "gcs"})


def test_gee_config_rejects_env_prefix_for_env_name() -> None:
    with pytest.raises(ValidationError):
        GeeSourceConfig.model_validate({"service_account_env": "env:GEE_KEY"})


def test_load_sources_parses_gee_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEE_SA_FILE", "/tmp/gee-sa.json")
    path = tmp_path / "sources.yaml"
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
        "      service_account_file: env:GEE_SA_FILE\n"
        "      export_destination: gcs\n"
        "      gcs_bucket: demo-bucket\n"
        "      asset_ids:\n"
        "        gee-sst: ECMWF/ERA5_LAND/HOURLY\n",
        encoding="utf-8",
    )
    config = load_sources(path)
    gee = config.sources["gee"].gee
    assert gee is not None
    assert gee.project == "demo-project"
    assert gee.service_account_file == "/tmp/gee-sa.json"
    assert gee.asset_ids == {"gee-sst": "ECMWF/ERA5_LAND/HOURLY"}


def test_credential_source_reads_service_account_json_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "client_email": "svc@example.com",
        "private_key": "-----BEGIN PRIVATE KEY-----",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    monkeypatch.setenv("GEE_SA_JSON", json.dumps(payload))
    source = GeeCredentialSource(project="p", service_account_env="GEE_SA_JSON")
    assert source.load_service_account_info()["client_email"] == "svc@example.com"


def test_missing_service_account_env_error_names_variable_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEE_SA_JSON", raising=False)
    source = GeeCredentialSource(project="p", service_account_env="GEE_SA_JSON")
    with pytest.raises(SourceUnavailableError) as excinfo:
        source.load_service_account_info()
    text = str(excinfo.value)
    assert "GEE_SA_JSON" in text
    assert "private_key" not in text
