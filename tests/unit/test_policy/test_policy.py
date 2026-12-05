"""Policy Registry 与 Engine 的单元测试（含用户覆盖）。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from researchdatahub.core.errors import PolicyViolationError
from researchdatahub.policy import PlanFacts, PolicyEngine, build_engine, enforce, load_registry
from researchdatahub.policy.adapters import facts_from_download_plan

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def test_builtin_registry_loads_all_policies(tmp_path: Path) -> None:
    registry = load_registry(tmp_path)
    assert registry.version
    ids = registry.policy_ids()
    assert {"global-defaults", "ncar-era5-pressure-levels", "cds-era5-pressure-levels"} <= ids
    assert not registry.issues


def test_ncar_24h_request_is_rejected(tmp_path: Path) -> None:
    engine = build_engine(tmp_path)
    evaluation = engine.evaluate(
        PlanFacts(
            source_ids=("ncar",),
            dataset_id="era5-pressure-levels",
            variables=("clwc",),
            level_count=37,
            total_window_hours=24,
            request_count=1,
            concurrency=8,
            probe_size=True,
        )
    )
    assert evaluation.ok is False
    fields = {item.field for item in evaluation.violations}
    assert {"concurrency", "request_window_hours", "probe_size"} <= fields
    assert evaluation.registry_version


def test_compliant_ncar_request_passes(tmp_path: Path) -> None:
    evaluation = build_engine(tmp_path).evaluate(
        PlanFacts(
            source_ids=("ncar",),
            dataset_id="era5-pressure-levels",
            variables=("clwc",),
            level_count=37,
            total_window_hours=1,
            request_windows_hours=(1.0,),
            request_count=1,
            concurrency=2,
            probe_size=False,
        )
    )
    assert evaluation.ok is True


def test_cds_field_limit_is_enforced(tmp_path: Path) -> None:
    evaluation = build_engine(tmp_path).evaluate(
        PlanFacts(
            source_ids=("cds",),
            dataset_id="era5-pressure-levels",
            variables=("clwc", "ciwc", "crwc", "cswc"),
            level_count=37,
            total_window_hours=144,
            request_count=1,
            concurrency=2,
        )
    )
    assert evaluation.ok is False
    assert any(item.field == "fields_per_request" for item in evaluation.violations)


def test_user_policy_overrides_builtin(tmp_path: Path) -> None:
    user_dir = tmp_path / "policies"
    user_dir.mkdir()
    (user_dir / "ncar-era5-pressure-levels.v2.yaml").write_text(
        """
schema_version: "1"
policy_id: ncar-era5-pressure-levels
version: 2
title: local stricter override
scope: dataset
source: ncar
dataset: era5-pressure-levels
hard:
  max_request_window_hours: 3
evidence:
  - note: local calibration
status: active
""",
        encoding="utf-8",
    )
    registry = load_registry(tmp_path)
    policy = registry.get("ncar-era5-pressure-levels")
    assert policy.version == 2
    assert policy.hard.max_request_window_hours == 3
    evaluation = PolicyEngine(registry).evaluate(
        PlanFacts(
            source_ids=("ncar",),
            dataset_id="era5-pressure-levels",
            variables=("clwc",),
            level_count=37,
            total_window_hours=4,
            request_count=1,
        )
    )
    assert evaluation.ok is False
    assert any(item.allowed == 3 for item in evaluation.violations)


def test_enforce_raises_structured_error(tmp_path: Path) -> None:
    evaluation = build_engine(tmp_path).evaluate(
        PlanFacts(source_ids=("ncar",), dataset_id="era5-pressure-levels", concurrency=8)
    )
    with pytest.raises(PolicyViolationError) as raised:
        enforce(evaluation)
    assert raised.value.violations
    assert raised.value.detail["status"] == "policy_violation"


def test_download_plan_adapter_extracts_split_and_concurrency(tmp_path: Path) -> None:
    plan = SimpleNamespace(
        routes=[SimpleNamespace(source_id="ncar", selected=True)],
        dataset_id="era5-pressure-levels",
        dataset_version=None,
        variables=[SimpleNamespace(name="clwc")],
        vertical=SimpleNamespace(levels=[1000] * 37),
        temporal=SimpleNamespace(
            start=datetime(2020, 1, 1, tzinfo=UTC),
            end=datetime(2020, 1, 2, tzinfo=UTC),
        ),
        split=SimpleNamespace(request_count=1, granularity="year-variable"),
        execution=SimpleNamespace(workers=8, per_source_limit=2),
    )
    facts = facts_from_download_plan(plan)
    assert facts.source_ids == ("ncar",)
    assert facts.level_count == 37
    assert facts.total_window_hours == 24
    evaluation = PolicyEngine(load_registry(tmp_path)).evaluate(facts)
    assert evaluation.ok is False
    assert {item.field for item in evaluation.violations} >= {
        "concurrency",
        "request_window_hours",
    }
