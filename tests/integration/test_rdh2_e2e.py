"""RDH 2.0 端到端：计划 → 校验 → 确认 → 并发下载 → 完整性验证。

不依赖真实 AI 与真实科研数据源：
* 数据源用 ``InMemorySourceAdapter``（返回真实 HTTP URL 的资产）；
* "远端"是进程内真实 HTTP 服务器（``TransferTestServer``），传输走真实 ``HttpTransportAdapter``；
* 校验与落盘走真实 ``IntegrityChecker`` + ``LocalStorageBackend``。
"""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.contract_fakes import InMemorySourceAdapter
from tests.unit.test_transfer.http_server import Resource, TransferTestServer

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.core.models import (
    AccessRoute,
    Checksum,
    SourceAsset,
    SourceMetadata,
    SpatialExtent,
    TemporalExtent,
    VariableSpec,
    VerticalLevelKind,
    VerticalLevels,
)
from researchdatahub.studio.assemble import RequirementPayload, assemble_plan
from researchdatahub.studio.models import RouteProposal
from researchdatahub.transfer.http import HttpTransportAdapter
from researchdatahub.transfer.retry import RetryPolicy


def _payload() -> RequirementPayload:
    return RequirementPayload(
        title="Mock 数据集回归",
        dataset_id="mock-dataset",
        product="MOCK",
        product_type="reanalysis",
        time_definition="utc_hourly",
        variables=[VariableSpec(name="clwc", units="kg kg-1")],
        temporal=TemporalExtent(
            start=datetime(2010, 5, 1, tzinfo=UTC), end=datetime(2010, 6, 1, tzinfo=UTC)
        ),
        spatial=SpatialExtent(west=70, east=105, south=25, north=40, grid_degrees=0.25),
        vertical=VerticalLevels(
            kind=VerticalLevelKind.PRESSURE, levels=[1000.0, 975.0], units="hPa"
        ),
        split_granularity="variable",
    )


@pytest.fixture
def server() -> TransferTestServer:
    instance = TransferTestServer()
    try:
        yield instance
    finally:
        instance.close()


def test_end_to_end_plan_confirm_download_validate(
    tmp_path: Path, server: TransferTestServer
) -> None:
    body = b"RDH2-E2E-" + bytes(range(256)) * 32
    server.add("/mock/clwc.nc", Resource(body=body))
    digest = "sha256:" + hashlib.sha256(body).hexdigest()

    asset = SourceAsset(
        asset_id="asset-clwc",
        source_id="mock",
        dataset_id="mock-dataset",
        access_route=AccessRoute.HTTPS,
        origin_uri=server.url("/mock/clwc.nc"),
        file_name="mock_clwc.nc",
        size_bytes=len(body),
        checksum=Checksum(value=digest),
        metadata=SourceMetadata(
            source_id="mock",
            display_name="Mock Source",
            provider="Test Fixture",
            access_route=AccessRoute.HTTPS,
            dataset_id="mock-dataset",
            origin_uri=server.url("/mock/clwc.nc"),
            retrieved_at=datetime.now(UTC),
        ),
        discovered_at=datetime.now(UTC),
    )
    adapter = InMemorySourceAdapter(source_id="mock", routes=frozenset({"https"}), assets=[asset])

    context = build_context(
        AppSettings(
            config_path=Path("configs/defaults.yaml"),
            storage_root=str(tmp_path / "rdh"),
        )
    )
    # 模拟"已完成资格验证"：本地经验注册表里有该路线的真实记录。
    # 计划里自报的 qualification 必须与这里的记录一致，确认才会通过。
    from researchdatahub.routing.models import (
        AdapterImplementationStatus,
        CheckStatus,
        Route,
        RouteCapabilities,
        RouteQualification,
        RouteStatus,
    )

    assert context.route_registry is not None
    context.route_registry.upsert(
        Route(
            id="mock-https",
            source="mock",
            dataset="mock-dataset",
            transport="https",
            adapter="http",
            capabilities=RouteCapabilities(
                dataset=CheckStatus.PASS,
                variables={"clwc": CheckStatus.PASS},
                temporal_coverage=CheckStatus.PASS,
                temporal_resolution=CheckStatus.PASS,
                spatial_coverage=CheckStatus.PASS,
                spatial_resolution=CheckStatus.PASS,
                vertical_levels=CheckStatus.PASS,
                format=CheckStatus.PASS,
                subset=CheckStatus.PASS,
                authentication=CheckStatus.PASS,
                transport=CheckStatus.PASS,
            ),
            adapter_status=AdapterImplementationStatus.IMPLEMENTED,
            status=RouteStatus.AVAILABLE,
            qualification=RouteQualification.QUALIFIED,
        )
    )
    context.adapter_override = [adapter]
    context.transport_override = [
        HttpTransportAdapter(
            config=context.app_config.defaults.transfer,
            retry=RetryPolicy.from_config(context.app_config.defaults.retry),
        )
    ]

    routes = [
        RouteProposal(
            route_id="mock-https",
            source_id="mock",
            dataset_id="mock-dataset",
            transport="https",
            adapter="http",
            qualification="QUALIFIED",
            capability_status="PASS",
            reason="qualified by fixture",
        )
    ]
    plan = assemble_plan(
        _payload(), routes=routes, storage_root=str(tmp_path / "rdh" / "raw")
    )

    app = create_app(context=context, require_local_key=False)
    client = TestClient(app)

    created = client.post("/api/plans/drafts", json={"plan": plan.to_json_dict()})
    assert created.status_code == 201, created.text
    plan_id = created.json()["plan_id"]

    report = client.post(f"/api/plans/{plan_id}/validate", json={"stage": "confirm"})
    assert report.status_code == 200
    assert report.json()["passed"], report.json()

    confirmed = client.post(
        f"/api/plans/{plan_id}/confirm", json={"confirmed_by": "e2e-test"}
    )
    assert confirmed.status_code == 200, confirmed.text
    confirmed_body = confirmed.json()
    assert confirmed_body["status"] == "CONFIRMED"

    job = client.post("/api/jobs", json={"plan_id": plan_id, "run_now": True})
    assert job.status_code == 201, job.text
    job_id = job.json()["job_id"]

    deadline = time.time() + 60
    job_state = "PENDING"
    while time.time() < deadline:
        jobs = client.get("/api/jobs").json()["jobs"]
        current = next(item for item in jobs if item["job_id"] == job_id)
        job_state = current["state"]
        if job_state in {"COMPLETED", "FAILED", "CANCELLED", "PAUSED"}:
            break
        time.sleep(0.2)
    assert job_state == "COMPLETED", current

    snapshot = client.get("/api/downloads/snapshot").json()
    assert snapshot["counts"]["COMPLETED"] == 1, snapshot
    assert snapshot["failed_tasks"] == 0, snapshot

    request_id = f"{plan_id}-v{confirmed_body['version']}"
    validation = client.get(f"/api/validation/{request_id}")
    assert validation.status_code == 200, validation.text
    report_body = validation.json()
    assert report_body["total_files"] == 1, report_body
    assert report_body["complete"] is True, report_body

    files = report_body["files"]
    recorded = Path(files[0]["path"])
    assert recorded.is_file(), recorded
    assert recorded.read_bytes() == body
    assert recorded.is_relative_to(tmp_path / "rdh"), recorded


def test_fabricated_qualification_is_rejected(tmp_path: Path) -> None:
    """计划自报 QUALIFIED 但本地没有路线证据时，确认必须失败。"""
    from researchdatahub.api.context import AppSettings, build_context

    context = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )
    routes = [
        RouteProposal(
            route_id="totally-made-up",
            source_id="mock",
            dataset_id="mock-dataset",
            transport="https",
            adapter="http",
            qualification="QUALIFIED",
            capability_status="PASS",
            reason="自报通过",
        )
    ]
    plan = assemble_plan(_payload(), routes=routes, storage_root=str(tmp_path / "raw"))
    saved = context.studio.save_draft(plan)
    report = context.studio.validate(saved.plan_id, stage="confirm")
    assert report.passed is False
    assert "route.unverified_route" in {item.code for item in report.findings}


def test_plan_rejects_unqualified_route_at_confirm(tmp_path: Path) -> None:
    """未资格验证的路线不得进入执行：draft 只警告，confirm 必须失败。"""
    from researchdatahub.manifest.connection import ManifestConnectionFactory
    from researchdatahub.studio.service import PlanStudioService
    from researchdatahub.studio.store import StudioStore

    factory = ManifestConnectionFactory(tmp_path / "manifest.db")
    factory.initialize()
    service = PlanStudioService(StudioStore(factory), storage_probe=lambda root, size: (True, "ok"))

    routes = [
        RouteProposal(
            route_id="mock-https",
            source_id="mock",
            dataset_id="mock-dataset",
            transport="https",
            adapter="http",
            qualification="DISCOVERED",
            capability_status="UNKNOWN",
            reason="not verified yet",
        )
    ]
    plan = assemble_plan(_payload(), routes=routes, storage_root=str(tmp_path / "raw"))
    saved = service.save_draft(plan)

    draft = service.validate(saved.plan_id, stage="draft")
    assert draft.passed is True
    assert {item.code for item in draft.findings} >= {"route.capability_unknown"}

    confirm = service.validate(saved.plan_id, stage="confirm")
    assert confirm.passed is False
    from researchdatahub.studio.errors import PlanNotConfirmableError

    with pytest.raises(PlanNotConfirmableError):
        service.confirm(saved.plan_id, confirmed_by="tester")


def test_cds_restricted_policy_never_selects_cds(tmp_path: Path) -> None:
    from researchdatahub.studio.models import RoutePolicyKind

    payload = _payload().model_copy(update={"policy": RoutePolicyKind.CDS_RESTRICTED})
    routes = [
        RouteProposal(
            route_id="cds-era5",
            source_id="cds",
            dataset_id="mock-dataset",
            transport="cds_api",
            adapter="cds",
            qualification="QUALIFIED",
            capability_status="PASS",
            reason="cds candidate",
        ),
        RouteProposal(
            route_id="ncar-https",
            source_id="ncar",
            dataset_id="mock-dataset",
            transport="https",
            adapter="https",
            qualification="DISCOVERED",
            capability_status="UNKNOWN",
            reason="bulk candidate",
        ),
    ]
    plan = assemble_plan(payload, routes=routes, storage_root=str(tmp_path / "raw"))
    assert plan.selected_route is not None
    assert plan.selected_route.source_id == "ncar"


def test_storage_targets_are_predetermined(tmp_path: Path) -> None:
    payload = _payload()
    routes = [
        RouteProposal(
            route_id="mock-https",
            source_id="mock",
            dataset_id="mock-dataset",
            transport="https",
            adapter="http",
            qualification="QUALIFIED",
            capability_status="PASS",
            reason="ok",
        )
    ]
    plan = assemble_plan(payload, routes=routes, storage_root=str(tmp_path / "raw"))
    assert plan.storage.targets, "计划必须预分配存储目标"
    target = plan.storage.targets[0]
    assert target.relative_dir.startswith("mock-dataset/")
    assert target.file_name.endswith(".nc")
    assert plan.split.request_count == len(plan.storage.targets)
    assert plan.storage.estimated_bytes == sum(t.expected_bytes for t in plan.storage.targets)
    # 时间区间只有 5 月一个月：变量粒度下仍应是 1 个请求
    assert plan.split.request_count == 1
    assert plan.temporal.end - plan.temporal.start == timedelta(days=31)
