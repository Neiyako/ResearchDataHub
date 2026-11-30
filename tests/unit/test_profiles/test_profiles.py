"""Profile Store / 匹配 / 版本化的单元测试。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from researchdatahub.core.errors import ProfileError
from researchdatahub.profiles.matching import resolve_requirement
from researchdatahub.profiles.service import (
    create_profile,
    inspect_profile,
    search_profiles,
    update_profile,
    validate_profile,
)
from researchdatahub.profiles.store import ProfileStore

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def _payload() -> dict[str, object]:
    return {
        "profile_id": "test-era5",
        "name": "Test ERA5",
        "description": "unit test profile",
        "dataset": {"dataset_id": "era5-pressure-levels", "name": "ERA5"},
        "variables": [{"name": "t", "units": "K"}],
        "temporal": {"resolution": "hourly"},
        "spatial": {
            "resolution_degrees": 0.25,
            "regions": {
                "box": {"latitude": {"min": 0, "max": 10}, "longitude": {"min": 0, "max": 10}}
            },
        },
        "vertical": {"kind": "pressure_levels", "levels": 1},
        "created_at": NOW.isoformat(),
        "updated_at": NOW.isoformat(),
    }


def test_builtin_profile_is_discoverable(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path)
    assert "era5-cloud-water" in {profile.profile_id for profile in store.latest()}
    found = search_profiles(store, query="ERA5 云水")
    assert found["count"] >= 1
    assert found["profiles"][0]["profile_id"] == "era5-cloud-water"


def test_resolve_reuses_variables_and_region(tmp_path: Path) -> None:
    resolved = resolve_requirement(
        ProfileStore(tmp_path),
        text=(
            "ERA5 cloud water over the Tibetan Plateau research region, "
            "May to September, in 2010, 2012, and 2015"
        ),
    )
    requirement = resolved["requirement"]
    assert [item["name"] for item in requirement["variables"]] == ["clwc", "ciwc", "crwc", "cswc"]
    assert requirement["spatial"]["latitude"] == {"min": 25.0, "max": 40.0}
    assert requirement["temporal"]["months"] == [5, 6, 7, 8, 9]
    assert requirement["profile"]["verification_status"] == "draft"
    assert any("draft" in warning for warning in resolved["warnings"])


def test_create_and_update_keep_version_history(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path)
    first = create_profile(store, _payload(), now=NOW)
    assert first.version == 1
    assert first.verification_status.value == "draft"

    second = update_profile(
        store,
        "test-era5",
        {"variables": [{"name": "t", "units": "K"}, {"name": "q", "units": "kg kg**-1"}]},
        expected_version=1,
        now=NOW,
    )
    assert second.version == 2
    assert store.versions("test-era5") == (1, 2)
    assert len(second.variables) == 2

    with pytest.raises(ProfileError):
        update_profile(
            store,
            "test-era5",
            {"description": "concurrent edit"},
            expected_version=1,
            now=NOW,
        )


def test_inspect_reports_versions_and_stale(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path)
    create_profile(store, _payload(), now=NOW)
    inspected = inspect_profile(store, "test-era5")
    assert inspected["versions"] == [1]
    assert inspected["stale"] is True  # 没有 last_verified_at


def test_validate_fails_when_dataset_is_not_declared(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path)
    profile = create_profile(store, _payload(), now=NOW)
    sources = SimpleNamespace(sources={"ncar": SimpleNamespace(datasets=["another-dataset"])})
    report = validate_profile(profile, sources_config=sources)  # type: ignore[arg-type]
    assert report["ok"] is False
    assert any(
        item["check"] == "dataset_declared" and item["status"] == "FAIL"
        for item in report["checks"]
    )
