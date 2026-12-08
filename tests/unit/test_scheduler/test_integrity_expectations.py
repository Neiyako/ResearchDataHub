"""完整性期望值：资产级变量优先，动态生成端点不比较声明大小。"""

from __future__ import annotations

from typing import Any, cast

from tests.conftest import make_asset, make_request, make_source_metadata, make_task

from researchdatahub.core.integrity_expectations import (
    checks_for,
    declared_asset_variables,
    expected_metadata_for,
    is_dynamic_size,
)
from researchdatahub.core.models import IntegrityCheckKind
from researchdatahub.core.ports import ManifestRepository


class _Repo:
    def __init__(self, request: object) -> None:
        self.request = request

    def get_request(self, request_id: str) -> object:
        return self.request


def _repo(request: object) -> ManifestRepository:
    return cast(ManifestRepository, _Repo(request))


def _task(**asset_overrides: Any) -> Any:
    metadata = asset_overrides.pop("metadata", None) or make_source_metadata(
        origin_uri="https://example.org/a.nc"
    )
    asset = make_asset(metadata=metadata, origin_uri="https://example.org/a.nc", **asset_overrides)
    return make_task(asset=asset, request_id="req-test")


def test_declared_asset_variables_are_read_from_supported_keys() -> None:
    extensions = {
        "rda.variable_names": ["t2m", "T2M", " "],
        "custom.variables": ["tp"],
        "unrelated": ["nope"],
    }
    assert declared_asset_variables(extensions) == ("t2m", "T2M", "tp")


def test_asset_declaration_wins_over_request_wide_variables() -> None:
    request = make_request(request_id="req-test")
    metadata = make_source_metadata(
        origin_uri="https://example.org/a.nc",
        extensions={"rda.variable_names": ["t2m"]},
    )
    task = _task(metadata=metadata)
    expected = expected_metadata_for(_repo(request), task)
    assert expected is not None
    assert expected["variables"] == ["t2m"]


def test_without_asset_declaration_request_variables_are_used() -> None:
    request = make_request(request_id="req-test")
    task = _task()
    expected = expected_metadata_for(_repo(request), task)
    assert expected is not None
    assert expected["variables"] == [spec.name for spec in request.metadata.variables]


def test_dynamic_size_assets_do_not_run_size_match() -> None:
    request = make_request(
        request_id="req-test",
        checks=[IntegrityCheckKind.SIZE_MATCH, IntegrityCheckKind.CHECKSUM_MATCH],
    )
    metadata = make_source_metadata(
        origin_uri="https://example.org/a.nc",
        extensions={"transfer.dynamic_size": True},
    )
    task = _task(metadata=metadata, size_bytes=1234)
    kinds = checks_for([IntegrityCheckKind.SIZE_MATCH], _repo(request), task)
    assert IntegrityCheckKind.SIZE_MATCH.value not in kinds
    assert IntegrityCheckKind.CHECKSUM_MATCH.value in kinds


def test_missing_remote_checksum_skips_checksum_match() -> None:
    request = make_request(request_id="req-test", checks=[IntegrityCheckKind.CHECKSUM_MATCH])
    task = _task(checksum=None)
    assert checks_for([IntegrityCheckKind.CHECKSUM_MATCH], _repo(request), task) == ()


def test_zero_declared_size_skips_size_match() -> None:
    request = make_request(request_id="req-test", checks=[IntegrityCheckKind.SIZE_MATCH])
    task = _task(size_bytes=0)
    assert checks_for([IntegrityCheckKind.SIZE_MATCH], _repo(request), task) == ()


def test_is_dynamic_size_accepts_string_true() -> None:
    metadata = make_source_metadata(
        origin_uri="https://example.org/a.nc", extensions={"transfer.dynamic_size": "TRUE"}
    )
    task = _task(metadata=metadata)
    assert is_dynamic_size(task.asset) is True
