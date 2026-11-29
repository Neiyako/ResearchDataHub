"""交接服务：离线排队、成功登记、幂等、失败分类与重试。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, ClassVar

import pytest
from tests.unit.test_integrations.handoff_support import cloud_fixture, patch_detail

from researchdatahub.config.models import ManifestConfig
from researchdatahub.core.errors import RdhError
from researchdatahub.integrations import service
from researchdatahub.integrations.dbas import DbasResult
from researchdatahub.integrations.service import (
    dbas_status,
    export_manifest,
    import_queue_summary,
    list_imports,
    retry_import,
    save_dbas_config,
    send_to_dbas,
    sync_pending,
)
from researchdatahub.manifest.connection import ManifestConnectionFactory


class _ServiceContext:
    def __init__(self, tmp_path: Path, data_root: Path) -> None:
        self.storage_root = tmp_path / "state"
        self.ai_home = tmp_path / "state" / "ai"
        self._data_root = data_root
        self.factory = ManifestConnectionFactory(
            tmp_path / "manifest.db", config=ManifestConfig()
        )
        self.factory.initialize()
        self.bus: Any = None

    def default_data_root(self, **_kwargs: object) -> str:
        return str(self._data_root)

    def progress_bus(self) -> Any:
        if self.bus is None:
            from researchdatahub.progress import EventBroker

            self.bus = EventBroker()
        return self.bus


class _FakeClient:
    """可编程 DBAS 客户端；记录调用参数，不启动子进程。"""

    result: DbasResult = DbasResult(ok=True, status="imported", payload={})
    calls: ClassVar[list[dict[str, Any]]] = []

    def __init__(self, settings: object) -> None:
        self.settings = settings

    def import_manifest(self, manifest_path: Path, **kwargs: Any) -> DbasResult:
        self.calls.append({"path": manifest_path, **kwargs})
        return type(self).result

    def health(self, *, probe: bool = False) -> dict[str, object]:
        return {"reachable": True, "probe": "PASS" if probe else "SKIPPED"}

    def describe(self) -> dict[str, object]:
        return {"reachable": True}


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[_ServiceContext, dict]:
    context_fixture, detail = cloud_fixture(tmp_path)
    context = _ServiceContext(tmp_path, Path(detail["storage"]["root"]))
    # 复用同一份 data_root / 文件，但换成带真实 SQLite 的 context。
    context.storage_root = context_fixture.storage_root
    context.ai_home = context_fixture.ai_home
    context.bus = context_fixture.bus
    patch_detail(monkeypatch, detail)
    _FakeClient.calls = []
    monkeypatch.setattr(service, "DbasClient", _FakeClient)
    return context, detail


def _enable(context: _ServiceContext, tmp_path: Path) -> None:
    dbas_root = tmp_path / "dbas"
    (dbas_root / "src").mkdir(parents=True)
    save_dbas_config(
        context,
        {
            "enabled": True,
            "python": sys.executable,
            "project_root": str(dbas_root),
            "mode": "reference",
        },
    )


def test_disabled_dbas_keeps_request_queued(setup: tuple[_ServiceContext, dict]) -> None:
    context, _detail = setup
    result = send_to_dbas(context, "plan-1")
    assert result["result"]["status"] == "queued"
    assert result["import"]["state"] == "IMPORT_REQUESTED"
    assert "disabled" in str(result["import"]["error"])
    assert Path(result["manifest"]["path"]).is_file()
    rows = list_imports(context, view_id="plan-1")
    assert len(rows) == 1
    assert import_queue_summary(context)["IMPORT_REQUESTED"] == 1


def test_enabled_import_registers_and_does_not_duplicate(
    setup: tuple[_ServiceContext, dict], tmp_path: Path
) -> None:
    context, _detail = setup
    _enable(context, tmp_path)
    _FakeClient.result = DbasResult(
        ok=True,
        status="imported",
        payload={
            "dataset_id": "era5_cloud_water",
            "volume_id": "vol-rdh",
            "files_total": 1,
            "files_registered": 1,
            "files_verified": 1,
            "files_failed": 0,
        },
    )
    first = send_to_dbas(context, "plan-1", dataset_id="era5_cloud_water")
    assert first["import"]["state"] == "REGISTERED"
    assert first["import"]["remote_dataset_id"] == "era5_cloud_water"
    assert first["import"]["files_verified"] == 1
    second = send_to_dbas(context, "plan-1", dataset_id="era5_cloud_water")
    assert second["import"]["state"] == "REGISTERED"
    assert len(list_imports(context)) == 1
    assert len(_FakeClient.calls) == 2


def test_validation_failure_needs_attention(
    setup: tuple[_ServiceContext, dict], tmp_path: Path
) -> None:
    context, _detail = setup
    _enable(context, tmp_path)
    _FakeClient.result = DbasResult(
        ok=False,
        status="validation_failed",
        payload={"errors": ["checksum mismatch: era5/2010/file.nc"]},
        returncode=2,
    )
    result = send_to_dbas(context, "plan-1")
    assert result["import"]["state"] == "NEEDS_ATTENTION"
    assert "checksum mismatch" in str(result["import"]["error"])


def test_retry_registered_is_noop(
    setup: tuple[_ServiceContext, dict], tmp_path: Path
) -> None:
    context, _detail = setup
    _enable(context, tmp_path)
    _FakeClient.result = DbasResult(ok=True, status="imported", payload={})
    sent = send_to_dbas(context, "plan-1")
    calls_before = len(_FakeClient.calls)
    retried = retry_import(context, str(sent["import"]["import_id"]))
    assert retried["result"]["status"] == "already_imported"
    assert len(_FakeClient.calls) == calls_before


def test_sync_pending_after_dbas_recovers(
    setup: tuple[_ServiceContext, dict], tmp_path: Path
) -> None:
    context, _detail = setup
    queued = send_to_dbas(context, "plan-1")
    assert queued["import"]["state"] == "IMPORT_REQUESTED"
    _enable(context, tmp_path)
    _FakeClient.result = DbasResult(ok=True, status="imported", payload={"files_total": 1})
    synced = sync_pending(context)
    assert synced["attempted"] == 1
    assert list_imports(context)[0]["state"] == "REGISTERED"


def test_retry_missing_manifest_fails_explicitly(
    setup: tuple[_ServiceContext, dict], tmp_path: Path
) -> None:
    context, _detail = setup
    queued = send_to_dbas(context, "plan-1")
    Path(queued["manifest"]["path"]).unlink()
    _enable(context, tmp_path)
    with pytest.raises(RdhError):
        retry_import(context, str(queued["import"]["import_id"]))


def test_status_reports_queue_without_calling_dbas(
    setup: tuple[_ServiceContext, dict]
) -> None:
    context, _detail = setup
    status = dbas_status(context, probe=False)
    assert status["queue"]["total"] == 0
    assert status["settings"]["enabled"] is False
    assert status["recent"] == []


def test_export_only_does_not_contact_dbas(
    setup: tuple[_ServiceContext, dict]
) -> None:
    context, _detail = setup
    exported = export_manifest(context, "plan-1")
    assert exported["import"]["state"] == "EXPORT_READY"
    assert _FakeClient.calls == []
    assert exported["manifest"]["integrity"]["status"] == "PASSED"
