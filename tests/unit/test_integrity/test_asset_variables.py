"""逐资产变量校验 + 大小写/原生别名桥接（issue #11）。"""

from __future__ import annotations

from pathlib import Path

from tests.unit.test_integrity.integrity_helpers import make_context

from researchdatahub.core.models import IntegrityStatus
from researchdatahub.integrity.checker import IntegrityChecker, NetcdfSummary


def _probe(variables: tuple[str, ...]):
    def probe(_path: Path) -> NetcdfSummary:
        return NetcdfSummary(
            engine="fake",
            data_model="netcdf4",
            variables=variables,
            dimensions=("time", "level", "latitude", "longitude"),
        )

    return probe


def _write(path: Path) -> Path:
    path.write_bytes(b"CDF\x01" + b"\x00" * 64)
    return path


def test_single_variable_file_passes_with_native_alias(tmp_path: Path) -> None:
    path = _write(tmp_path / "ciwc.nc")
    record, task = make_context(path, file_name="ciwc.nc")
    checker = IntegrityChecker(netcdf_probe=_probe(("CIWC", "time", "level")))
    report = checker.check(
        record,
        task=task,
        kinds=["variable_present", "metadata_consistent"],
        expected_metadata={
            "variables": ["ciwc"],
            "native_names": {"ciwc": ["CIWC"]},
        },
    )
    assert report.status is IntegrityStatus.PASSED, report.failures


def test_case_insensitive_match_without_explicit_alias(tmp_path: Path) -> None:
    path = _write(tmp_path / "ciwc2.nc")
    record, task = make_context(path, file_name="ciwc2.nc")
    checker = IntegrityChecker(netcdf_probe=_probe(("CIWC",)))
    report = checker.check(
        record,
        task=task,
        kinds=["variable_present", "metadata_consistent"],
        expected_metadata={"variables": ["ciwc"]},
    )
    assert report.status is IntegrityStatus.PASSED, report.failures


def test_missing_current_asset_variable_still_fails(tmp_path: Path) -> None:
    path = _write(tmp_path / "clwc.nc")
    record, task = make_context(path, file_name="clwc.nc")
    checker = IntegrityChecker(netcdf_probe=_probe(("CIWC",)))
    report = checker.check(
        record,
        task=task,
        kinds=["variable_present"],
        expected_metadata={"variables": ["clwc"], "native_names": {"clwc": ["CLWC"]}},
    )
    assert report.status is IntegrityStatus.FAILED
    assert any("missing variables" in failure for failure in report.failures)
