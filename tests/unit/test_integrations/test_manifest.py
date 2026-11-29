"""RDH → DBAS 清单：确定性、验证门槛、路径安全、无凭据。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from researchdatahub.core.errors import RdhError
from researchdatahub.integrations import manifest as manifest_module
from researchdatahub.integrations.manifest import (
    build_export_manifest,
    canonical_idempotency_key,
    write_manifest,
)


class _Context:
    def __init__(self, storage_root: Path, data_root: Path) -> None:
        self.storage_root = storage_root
        self.ai_home = storage_root / "ai"
        self._data_root = data_root

    def default_data_root(self, **_kwargs: object) -> str:
        return str(self._data_root)


def _fixture(
    tmp_path: Path, *, integrity: str = "PASSED", deleted: bool = False
) -> tuple[_Context, dict[str, object]]:
    storage_root = tmp_path / "state"
    data_root = tmp_path / "data"
    (data_root / "era5" / "2010").mkdir(parents=True)
    payload = b"clwc-ciwc-crwc-cswc" * 10
    target = data_root / "era5" / "2010" / "e5.1-cloud-2010-05.nc"
    target.write_bytes(payload)
    checksum = "sha256:" + hashlib.sha256(payload).hexdigest()
    detail: dict[str, object] = {
        "view": {
            "view_id": "plan-1",
            "title": "ERA5 · clwc, ciwc 等 4 个变量 · 2010-05..2010-09",
            "plan_id": "plan-1",
            "request_ids": ["req-cloud-1"],
            "dataset_id": "era5-pressure-levels",
            "variables": ["clwc", "ciwc", "crwc", "cswc"],
            "temporal": {"start": "2010-05-01", "end": "2010-09-30"},
            "source_ids": ["cds"],
            "status": "COMPLETED",
            "storage_root": str(data_root),
        },
        "plan": {
            "version": 2,
            "dataset_id": "era5-pressure-levels",
            "dataset_version": "e5.1",
            "product": "ERA5",
            "product_type": "reanalysis",
            "variables": [
                {"name": "clwc", "units": "kg kg-1"},
                {"name": "ciwc", "units": "kg kg-1"},
                {"name": "crwc", "units": "kg kg-1"},
                {"name": "cswc", "units": "kg kg-1"},
            ],
            "temporal": {"start": "2010-05-01", "end": "2010-09-30"},
            "spatial": {
                "west": 70.0,
                "east": 105.0,
                "south": 25.0,
                "north": 40.0,
                "grid_degrees": 0.25,
            },
            "vertical": {"kind": "pressure", "levels": [1000, 975], "units": "hPa"},
            "time_definition": "UTC hourly",
            "checks": ["size_match", "checksum_match"],
            "policy": "strict",
            "split": {"granularity": "day", "request_count": 153, "file_count": 1},
            "execution": {"workers": 2},
            "selected_route": {"route_id": "cds"},
        },
        "files": [
            {
                "file_id": "file-1",
                "local_path": str(target),
                "size_bytes": len(payload),
                "checksum": checksum,
                "source_id": "cds",
                "access_route": "https",
                "deleted": deleted,
                "integrity": {"status": integrity},
            }
        ],
        "tasks": [
            {
                "task_id": "task-1",
                "file_name": target.name,
                "finished_at": "2026-11-29T01:00:00+00:00",
                "state": "COMPLETED",
            }
        ],
        "integrity_reports": [
            {"checked_at": "2026-11-29T01:00:01+00:00", "status": integrity}
        ],
        "storage": {"root": str(data_root)},
    }
    return _Context(storage_root, data_root), detail


def _patch_detail(monkeypatch: pytest.MonkeyPatch, detail: dict[str, object]) -> None:
    monkeypatch.setattr(
        "researchdatahub.api.task_view.view_detail",
        lambda _context, _view_id: detail,
    )


def test_manifest_is_deterministic_and_relative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, detail = _fixture(tmp_path)
    _patch_detail(monkeypatch, detail)
    first = build_export_manifest(context, "plan-1")
    second = build_export_manifest(context, "plan-1")

    assert first["schema"] == "rdh.dataset-export/v1"
    assert first["manifest_id"] == second["manifest_id"]
    assert first["idempotency_key"] == second["idempotency_key"]
    assert first["files"][0]["relative_path"] == "era5/2010/e5.1-cloud-2010-05.nc"
    assert first["files"][0]["checksum_algorithm"] == "sha256"
    assert first["integrity"]["status"] == "PASSED"
    assert first["integrity"]["verified_file_count"] == 1
    assert first["dataset"]["temporal_range"]["start"] == "2010-05-01"
    assert first["provenance"]["data_root"] == str((tmp_path / "data").resolve())
    assert first["import"]["mode"] == "reference"

    key = canonical_idempotency_key(first["dataset"], first["files"])
    assert key == first["idempotency_key"]


def test_manifest_refuses_unverified_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, detail = _fixture(tmp_path, integrity="UNKNOWN")
    _patch_detail(monkeypatch, detail)
    with pytest.raises(RdhError) as excinfo:
        build_export_manifest(context, "plan-1")
    assert "not fully verified" in excinfo.value.message


def test_manifest_can_be_forced_for_diagnosis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, detail = _fixture(tmp_path, integrity="UNKNOWN")
    _patch_detail(monkeypatch, detail)
    manifest = build_export_manifest(context, "plan-1", allow_incomplete=True)
    assert manifest["integrity"]["status"] != "PASSED"
    assert "不得视为完整交付" in manifest["integrity"]["validation_summary"]


def test_missing_file_is_detected_even_if_report_says_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, detail = _fixture(tmp_path)
    target = Path(detail["files"][0]["local_path"])
    target.unlink()
    _patch_detail(monkeypatch, detail)
    with pytest.raises(RdhError):
        build_export_manifest(context, "plan-1")


def test_file_outside_data_root_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, detail = _fixture(tmp_path)
    outside = tmp_path / "elsewhere.nc"
    outside.write_bytes(b"x")
    detail["files"][0]["local_path"] = str(outside)
    detail["files"][0]["size_bytes"] = 1
    detail["files"][0]["checksum"] = "sha256:" + hashlib.sha256(b"x").hexdigest()
    _patch_detail(monkeypatch, detail)
    with pytest.raises(RdhError) as excinfo:
        build_export_manifest(context, "plan-1")
    assert "outside data_root" in str(excinfo.value.detail)


def test_manifest_contains_no_credential_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, detail = _fixture(tmp_path)
    _patch_detail(monkeypatch, detail)
    manifest = build_export_manifest(context, "plan-1")

    forbidden = {"api_key", "apikey", "password", "secret", "token", "credential"}

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                assert str(key).lower() not in forbidden
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(manifest)


def test_write_manifest_is_atomic_and_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, detail = _fixture(tmp_path)
    _patch_detail(monkeypatch, detail)
    manifest = build_export_manifest(context, "plan-1")
    path = write_manifest(manifest, tmp_path / "exports")
    assert path.is_file()
    assert not list((tmp_path / "exports").glob(".manifest-*"))
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["manifest_id"] == manifest["manifest_id"]
    assert loaded["schema"] == manifest_module.SCHEMA_VERSION
