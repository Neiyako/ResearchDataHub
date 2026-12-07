"""计划工作室：版本、确认闸门、策略与证据分级。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from researchdatahub.core.models import (
    SpatialExtent,
    TemporalExtent,
    VariableSpec,
    VerticalLevelKind,
    VerticalLevels,
)
from researchdatahub.manifest.connection import ManifestConnectionFactory
from researchdatahub.studio.assemble import RequirementPayload, assemble_plan, select_route
from researchdatahub.studio.errors import PlanNotConfirmableError, PlanStateError
from researchdatahub.studio.models import (
    AssertionKind,
    PlanAssertion,
    PlanStatus,
    RoutePolicyKind,
    RouteProposal,
)
from researchdatahub.studio.service import PlanStudioService
from researchdatahub.studio.store import StudioStore
from researchdatahub.studio.validator import validate_plan


def _payload(**overrides: object) -> RequirementPayload:
    base: dict[str, object] = {
        "title": "ERA5 云水回归",
        "dataset_id": "era5-pressure-levels",
        "product": "ERA5",
        "product_type": "reanalysis",
        "time_definition": "utc_hourly",
        "variables": [VariableSpec(name="clwc", units="kg kg-1")],
        "temporal": TemporalExtent(
            start=datetime(2010, 5, 1, tzinfo=UTC), end=datetime(2011, 6, 1, tzinfo=UTC)
        ),
        "spatial": SpatialExtent(west=70, east=105, south=25, north=40, grid_degrees=0.25),
        "vertical": VerticalLevels(
            kind=VerticalLevelKind.PRESSURE, levels=[1000.0, 975.0], units="hPa"
        ),
        "split_granularity": "variable-year",
    }
    base.update(overrides)
    return RequirementPayload(**base)  # type: ignore[arg-type]


def _routes(*, qualification: str = "QUALIFIED", capability: str = "PASS") -> list[RouteProposal]:
    return [
        RouteProposal(
            route_id="ncar-era5-https",
            source_id="ncar",
            dataset_id="era5-pressure-levels",
            transport="https",
            adapter="https",
            qualification=qualification,
            capability_status=capability,
            reason="fixture",
        ),
        RouteProposal(
            route_id="cds-era5-api",
            source_id="cds",
            dataset_id="era5-pressure-levels",
            transport="cds_api",
            adapter="cds",
            qualification=qualification,
            capability_status=capability,
            reason="fixture",
        ),
    ]


@pytest.fixture
def service(tmp_path: Path) -> PlanStudioService:
    factory = ManifestConnectionFactory(tmp_path / "manifest.db")
    factory.initialize()
    return PlanStudioService(
        StudioStore(factory), storage_probe=lambda root, required: (True, "ok")
    )


def _plan(tmp_path: Path, **plan_overrides: object):
    plan = assemble_plan(_payload(), routes=_routes(), storage_root=str(tmp_path / "raw"))
    return plan.model_copy(update=plan_overrides) if plan_overrides else plan


def test_bulk_first_prefers_non_cds(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    assert plan.selected_route is not None
    assert plan.selected_route.source_id == "ncar"


def test_cds_restricted_raises_with_only_cds(tmp_path: Path) -> None:
    from researchdatahub.studio.errors import StudioError

    with pytest.raises(StudioError):
        select_route([_routes()[1]], policy=RoutePolicyKind.CDS_RESTRICTED)


def test_unknown_capability_is_warning_in_draft_and_error_in_confirm(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    unverified = plan.model_copy(
        update={
            "routes": [
                route.model_copy(
                    update={"qualification": "DISCOVERED", "capability_status": "UNKNOWN"}
                )
                for route in plan.routes
            ]
        }
    )
    draft = validate_plan(unverified, stage="draft")
    confirm = validate_plan(unverified, stage="confirm")
    assert draft.passed is True
    assert confirm.passed is False
    assert any(item.code == "route.capability_unknown" for item in confirm.findings)


def test_unsupported_assertion_blocks_every_stage(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    blocked = plan.model_copy(
        update={
            "assertions": [
                PlanAssertion(
                    topic="vertical_levels",
                    statement="该产品不提供 37 个气压层",
                    kind=AssertionKind.UNSUPPORTED,
                    evidence=["CDS process schema 无 pressure_level"],
                )
            ]
        }
    )
    for stage in ("draft", "confirm"):
        report = validate_plan(blocked, stage=stage)  # type: ignore[arg-type]
        assert report.passed is False
        assert "capability.unsupported" in {item.code for item in report.findings}


def test_confirm_publishes_immutable_version(service: PlanStudioService, tmp_path: Path) -> None:
    saved = service.save_draft(_plan(tmp_path))
    assert saved.version == 1
    assert saved.status is PlanStatus.DRAFT

    confirmed = service.confirm(saved.plan_id, confirmed_by="tester")
    assert confirmed.status is PlanStatus.CONFIRMED
    assert confirmed.version == 2

    versions = service.versions(saved.plan_id)
    assert [item.version for item in versions] == [1, 2]
    assert versions[0].status is PlanStatus.DRAFT
    assert versions[1].status is PlanStatus.CONFIRMED
    assert versions[1].confirmed_by == "tester"

    with pytest.raises(PlanStateError):
        service.save_draft(confirmed.model_copy(update={"title": "偷偷修改"}))


def test_confirmed_plan_cannot_be_overwritten_by_concurrent_draft(
    service: PlanStudioService, tmp_path: Path
) -> None:
    saved = service.save_draft(_plan(tmp_path))
    service.confirm(saved.plan_id, confirmed_by="tester")
    stale = saved.model_copy(update={"version": 3, "status": PlanStatus.DRAFT})
    with pytest.raises(PlanStateError):
        service._store.save_plan_with_version(
            stale,
            service._snapshot(stale, status=PlanStatus.DRAFT, note="race"),
            expected_version=2,
        )
    current = service.get(saved.plan_id)
    assert current.status is PlanStatus.CONFIRMED
    assert current.version == 2


def test_stale_expected_version_is_rejected(service: PlanStudioService, tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    first = plan.model_copy(update={"version": 1})
    service._store.save_plan_with_version(
        first,
        service._snapshot(first, status=PlanStatus.DRAFT, note="first"),
        expected_version=0,
    )
    second = plan.model_copy(update={"version": 2, "title": "concurrent edit"})
    with pytest.raises(PlanStateError):
        service._store.save_plan_with_version(
            second,
            service._snapshot(second, status=PlanStatus.DRAFT, note="second"),
            expected_version=0,
        )
    assert service.get(plan.plan_id).version == 1


def test_route_evidence_must_match_full_identity(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    selected = plan.selected_route
    assert selected is not None

    def lookup(_route_id: str) -> dict[str, object]:
        return {
            "qualification": "QUALIFIED",
            "capability_status": "PASS",
            "source_id": selected.source_id,
            "dataset_id": "a-different-dataset",
            "transport": selected.transport,
            "adapter": selected.adapter,
        }

    report = validate_plan(plan, stage="confirm", capability_lookup=lookup)
    assert report.passed is False
    assert "route.claim_mismatch" in {item.code for item in report.findings}

    def matching(_route_id: str) -> dict[str, object]:
        return {
            "qualification": "QUALIFIED",
            "capability_status": "PASS",
            "source_id": selected.source_id,
            "dataset_id": selected.dataset_id,
            "transport": selected.transport,
            "adapter": selected.adapter,
        }

    assert validate_plan(plan, stage="confirm", capability_lookup=matching).passed is True


def test_confirm_requires_passing_validation(tmp_path: Path) -> None:
    factory = ManifestConnectionFactory(tmp_path / "manifest.db")
    factory.initialize()
    strict = PlanStudioService(
        StudioStore(factory), storage_probe=lambda root, required: (False, "空间不足")
    )
    saved = strict.save_draft(_plan(tmp_path))
    with pytest.raises(PlanNotConfirmableError):
        strict.confirm(saved.plan_id, confirmed_by="tester")


def test_confirm_requires_storage_targets(service: PlanStudioService, tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    broken = plan.model_copy(update={"storage": plan.storage.model_copy(update={"targets": []})})
    saved = service.save_draft(broken)
    report = service.validate(saved.plan_id, stage="confirm")
    assert report.passed is False
    assert "storage.no_targets" in {item.code for item in report.findings}


def test_storage_templates_render_by_granularity(tmp_path: Path) -> None:
    monthly = _payload(
        split_granularity="variable-month",
        temporal=TemporalExtent(
            start=datetime(2010, 5, 1, tzinfo=UTC), end=datetime(2010, 7, 1, tzinfo=UTC)
        ),
    )
    plan = assemble_plan(monthly, routes=_routes(), storage_root=str(tmp_path / "raw"))
    names = {target.file_name for target in plan.storage.targets}
    assert names == {"era5-pressure-levels_clwc_201005.nc", "era5-pressure-levels_clwc_201006.nc"}


def test_year_split_includes_partial_january(tmp_path: Path) -> None:
    """区间在 1 月 1 日的非零点结束，2011 年仍然属于计划覆盖范围。"""
    from researchdatahub.studio.storage_planner import build_storage_plan

    plan = build_storage_plan(
        dataset_id="era5",
        variables=[VariableSpec(name="clwc", units="kg kg-1")],
        temporal=TemporalExtent(
            start=datetime(2010, 5, 1, tzinfo=UTC),
            end=datetime(2011, 1, 1, 5, 0, tzinfo=UTC),
        ),
        spatial=SpatialExtent(west=70, east=105, south=25, north=40),
        vertical_levels=1,
        grid_degrees=0.25,
        root=str(tmp_path),
        granularity="variable-year",
    )
    years = {target.relative_dir.split("/")[-1] for target in plan.targets}
    assert years == {"2010", "2011"}


def test_storage_rejects_path_escape(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from researchdatahub.studio.storage_planner import build_storage_plan

    with pytest.raises(ValidationError):
        build_storage_plan(
            dataset_id="era5",
            variables=[VariableSpec(name="clwc", units="kg kg-1")],
            temporal=TemporalExtent(
                start=datetime(2010, 1, 1, tzinfo=UTC), end=datetime(2010, 2, 1, tzinfo=UTC)
            ),
            spatial=SpatialExtent(west=70, east=105, south=25, north=40),
            vertical_levels=1,
            grid_degrees=0.25,
            root=str(tmp_path),
            dataset_dir_template="../{variable}",
        )
