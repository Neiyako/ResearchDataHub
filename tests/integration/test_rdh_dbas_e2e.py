"""端到端：RDH 真实下载 → 校验 → 导出清单 → DBAS 登记（隔离 catalog）。

不使用 CDS 凭据，也不碰用户真实 DBAS 数据：
* 数据来自本地 HTTP 服务器上的**合成 NetCDF**（变量名按 ERA5 云水案例，明确标注为模拟）；
* RDH 走真实调度器 / 传输 / 完整性链；
* DBAS 使用临时项目根（symlink 到真实源码），catalog 在 tmp 下；
* 参照模式导入，不复制数据文件。
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from tests.conftest import make_metadata, make_request
from tests.unit.test_integrations.handoff_support import FakeContext
from tests.unit.test_scheduler.support import (
    create_and_submit,
    make_https_asset,
    serve_bytes,
)
from tests.unit.test_transfer.http_server import TransferTestServer

from researchdatahub.config.models import DefaultsConfig
from researchdatahub.integrations.dbas import DbasClient, DbasSettings
from researchdatahub.integrations.manifest import build_export_manifest, write_manifest
from researchdatahub.integrity.checker import IntegrityChecker
from researchdatahub.manifest.repository import SqliteManifestRepository
from researchdatahub.scheduler import build_scheduler
from researchdatahub.storage.local import LocalStorageBackend
from researchdatahub.transfer.http import HttpTransportAdapter
from researchdatahub.transfer.retry import RetryPolicy

DBAS_ROOT = Path("/Users/apple/Desktop/era5数据dbas")
DBAS_PYTHON = DBAS_ROOT / ".venv" / "bin" / "python"

pytestmark = pytest.mark.skipif(
    not (DBAS_ROOT / "src" / "dbas" / "importers" / "rdh_manifest.py").is_file()
    or not DBAS_PYTHON.is_file(),
    reason="DBAS checkout or its venv is not available on this machine",
)


def _synthetic_netcdf(tmp_path: Path) -> tuple[bytes, Path]:
    """生成与 ERA5 云水案例同形的**合成** NetCDF（不是真实科研数据）。"""
    import netCDF4
    import numpy as np

    path = tmp_path / "e5.1-cloud-2010-05.nc"
    dataset = netCDF4.Dataset(path, "w", format="NETCDF4")
    try:
        dataset.createDimension("time", 2)
        dataset.createDimension("level", 2)
        dataset.createDimension("latitude", 3)
        dataset.createDimension("longitude", 4)
        time = dataset.createVariable("time", "f8", ("time",))
        time.units = "hours since 2010-05-01 00:00:00"
        time[:] = [0.0, 1.0]
        level = dataset.createVariable("level", "f4", ("level",))
        level.units = "hPa"
        level[:] = [1000.0, 975.0]
        lat = dataset.createVariable("latitude", "f4", ("latitude",))
        lat.units = "degrees_north"
        lat[:] = [25.0, 32.5, 40.0]
        lon = dataset.createVariable("longitude", "f4", ("longitude",))
        lon.units = "degrees_east"
        lon[:] = [70.0, 81.67, 93.33, 105.0]
        for index, name in enumerate(("clwc", "ciwc", "crwc", "cswc")):
            variable = dataset.createVariable(
                name, "f4", ("time", "level", "latitude", "longitude")
            )
            variable.units = "kg kg-1"
            variable.long_name = f"synthetic {name}"
            variable[:] = np.full((2, 2, 3, 4), 0.0001 * (index + 1), dtype="f4")
        dataset.title = "RDH synthetic cloud-water fixture"
    finally:
        dataset.close()
    return path.read_bytes(), path


def _prepare_dbas_project(tmp_path: Path) -> Path:
    """隔离的 DBAS 项目根：源码 symlink + 本地 catalog 配置。"""
    root = tmp_path / "dbas-project"
    (root / "configs").mkdir(parents=True)
    (root / "src").symlink_to(DBAS_ROOT / "src", target_is_directory=True)
    (root / "configs" / "system.yaml").write_text(
        "home: home\n"
        "database:\n  path: home/catalog.db\n"
        "scan:\n  nc_extensions: ['.nc']\n  inventory_extensions: ['.nc']\n",
        encoding="utf-8",
    )
    return root


def test_rdh_download_to_dbas_registration(
    server: TransferTestServer,
    repo: SqliteManifestRepository,
    repo_factory: object,
    config: DefaultsConfig,
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body, _local = _synthetic_netcdf(tmp_path)
    serve_bytes(server, "/rdh-cloud.nc", body, content_type="application/x-netcdf")
    asset = make_https_asset(server, path="/rdh-cloud.nc", data=body)

    metadata = make_metadata(
        product="ERA5",
        product_type="reanalysis",
        variables=[
            {
                "name": "clwc",
                "units": "kg kg-1",
                "long_name": "Specific cloud liquid water content",
            },
            {
                "name": "ciwc",
                "units": "kg kg-1",
                "long_name": "Specific cloud ice water content",
            },
            {
                "name": "crwc",
                "units": "kg kg-1",
                "long_name": "Specific rain water content",
            },
            {
                "name": "cswc",
                "units": "kg kg-1",
                "long_name": "Specific snow water content",
            },
        ],
        temporal_coverage={"start": "2010-05-01T00:00:00Z", "end": "2010-05-02T00:00:00Z"},
        spatial_extent={
            "west": 70.0,
            "east": 105.0,
            "south": 25.0,
            "north": 40.0,
            "grid_degrees": 0.25,
        },
        vertical_levels={"kind": "pressure", "levels": [1000.0, 975.0], "units": "hPa"},
        data_version="e5.1",
    )
    request = make_request(
        request_id="req-dbas-e2e",
        dataset_id="era5-pressure-levels",
        metadata=metadata.model_dump(mode="json"),
        preferred_sources=["ncar"],
        max_sources=1,
        checks=["size_match", "checksum_match"],
    )

    transport = HttpTransportAdapter(
        config=config.transfer,
        retry=RetryPolicy(max_attempts=1, backoff_seconds=0.001, backoff_max_seconds=0.002),
        trust_env=False,
    )
    scheduler = build_scheduler(
        repo_factory=repo_factory,  # type: ignore[arg-type]
        storage=storage,
        integrity=integrity,
        transports=[transport],
        config=config,
        heartbeat_interval_seconds=5,
        lease_seconds=60,
    )
    try:
        plan = create_and_submit(
            scheduler=scheduler,
            repo=repo,
            request=request,
            assets=[asset],
            config=config,
        )
        scheduler.run(max_workers=1)
    finally:
        transport.close()

    tasks = list(repo.list_tasks(request_id=request.request_id))
    assert len(tasks) == 1
    assert tasks[0].state.value == "COMPLETED"
    files = list(repo.list_file_records(request_id=request.request_id))
    assert len(files) == 1
    record = files[0]
    reports = repo.list_integrity_reports(task_id=record.task_id)
    assert reports
    assert reports[-1].status.value.upper() == "PASSED"
    assert Path(record.local_path).is_file()
    assert hashlib.sha256(Path(record.local_path).read_bytes()).hexdigest() == (
        record.checksum.value.split(":", 1)[1]
    )

    # 用真实任务记录组装与前端视图同形的 detail，再生成清单。
    detail = {
        "view": {
            "view_id": plan.plan_id,
            "title": "ERA5 · clwc/ciwc/crwc/cswc · 2010-05",
            "plan_id": None,
            "request_ids": [request.request_id],
            "dataset_id": request.dataset_id,
            "variables": [item.name for item in metadata.variables],
            "temporal": {
                "start": metadata.temporal_coverage.start.isoformat(),
                "end": metadata.temporal_coverage.end.isoformat(),
            },
            "source_ids": ["ncar"],
            "status": "COMPLETED",
            "storage_root": str(storage.root),
        },
        "plan": {
            "version": 1,
            "dataset_id": request.dataset_id,
            "dataset_version": metadata.data_version,
            "product": metadata.product,
            "product_type": metadata.product_type,
            "variables": [
                {"name": item.name, "units": item.units, "long_name": item.long_name}
                for item in metadata.variables
            ],
            "temporal": {
                "start": metadata.temporal_coverage.start.isoformat(),
                "end": metadata.temporal_coverage.end.isoformat(),
            },
            "spatial": {
                "west": metadata.spatial_extent.west,
                "east": metadata.spatial_extent.east,
                "south": metadata.spatial_extent.south,
                "north": metadata.spatial_extent.north,
                "grid_degrees": metadata.spatial_extent.grid_degrees,
            },
            "vertical": {
                "kind": metadata.vertical_levels.kind.value,
                "levels": list(metadata.vertical_levels.levels),
                "units": metadata.vertical_levels.units,
            },
            "time_definition": metadata.time_definition,
            "checks": [str(item) for item in request.checks],
            "policy": "strict",
            "selected_route": {"route_id": "ncar-https"},
        },
        "files": [
            {
                "file_id": record.file_id,
                "local_path": record.local_path,
                "size_bytes": record.size_bytes,
                "checksum": record.checksum.value,
                "source_id": record.source_id,
                "access_route": record.access_route.value,
                "deleted": False,
                "integrity": {"status": reports[-1].status.value},
            }
        ],
        "tasks": [
            {
                "task_id": task.task_id,
                "file_name": task.asset.file_name,
                "finished_at": None if task.finished_at is None else task.finished_at.isoformat(),
                "state": task.state.value,
            }
            for task in tasks
        ],
        "integrity_reports": [
            {"checked_at": report.checked_at.isoformat(), "status": report.status.value}
            for report in reports
        ],
        "storage": {"root": str(storage.root)},
    }
    monkeypatch.setattr(
        "researchdatahub.api.task_view.view_detail", lambda _ctx, _view_id: detail
    )
    context = FakeContext(storage.root, storage.root)
    manifest = build_export_manifest(context, plan.plan_id, dataset_id="era5_cloud_water")
    assert manifest["integrity"]["status"] == "PASSED"
    assert [item["name"] for item in manifest["dataset"]["variables"]] == [
        "clwc",
        "ciwc",
        "crwc",
        "cswc",
    ]
    manifest_path = write_manifest(manifest, tmp_path / "exports")

    dbas_project = _prepare_dbas_project(tmp_path)
    client = DbasClient(
        DbasSettings(
            enabled=True,
            python=str(DBAS_PYTHON),
            project_root=str(dbas_project),
            mode="reference",
        )
    )
    result = client.import_manifest(
        manifest_path,
        data_root=str(storage.root),
        dataset_id="era5_cloud_water",
        volume_id="rdh-e2e",
        mode="reference",
    )
    assert result.ok, result.stderr or result.stdout
    assert result.payload["status"] == "imported"
    assert result.payload["dataset_id"] == "era5_cloud_water"
    assert result.payload["volume_id"] == "rdh-e2e"
    assert result.payload["files_verified"] == 1
    assert result.payload["metadata_parsed"] >= 1

    catalog = dbas_project / "home" / "catalog.db"
    assert catalog.is_file()
    connection = sqlite3.connect(catalog)
    try:
        volume = connection.execute(
            "SELECT root_path FROM volumes WHERE volume_id = 'rdh-e2e'"
        ).fetchone()
        dataset = connection.execute(
            "SELECT label, metadata_json FROM datasets WHERE dataset_id = 'era5_cloud_water'"
        ).fetchone()
        file_row = connection.execute(
            "SELECT rel_path, dataset_id, fingerprint FROM files WHERE volume_id = 'rdh-e2e'"
        ).fetchone()
        variables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM variables WHERE file_id = "
                "(SELECT file_id FROM files WHERE volume_id = 'rdh-e2e')"
            )
        }
        dimensions = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM dimensions WHERE file_id = "
                "(SELECT file_id FROM files WHERE volume_id = 'rdh-e2e')"
            )
        }
        manifest_row = connection.execute(
            "SELECT dataset_id, mode FROM dataset_manifests WHERE manifest_id = ?",
            (manifest["manifest_id"],),
        ).fetchone()
        integrity_row = connection.execute(
            "SELECT status FROM dataset_integrity WHERE manifest_id = ?",
            (manifest["manifest_id"],),
        ).fetchone()
    finally:
        connection.close()

    assert volume is not None
    assert Path(volume[0]).resolve() == storage.root.resolve()
    assert dataset is not None
    assert "clwc" in (dataset[1] or "")
    assert file_row is not None
    assert file_row[1] == "era5_cloud_water"
    assert file_row[2] == manifest["files"][0]["checksum"]
    assert {"clwc", "ciwc", "crwc", "cswc"} <= variables
    assert {"time", "latitude", "longitude", "level"} <= dimensions
    assert manifest_row == ("era5_cloud_water", "reference")
    assert integrity_row == ("verified",)

    # 幂等重放：不新增文件、不新增数据集副本。
    replay = client.import_manifest(
        manifest_path,
        data_root=str(storage.root),
        dataset_id="era5_cloud_water",
        volume_id="rdh-e2e",
        mode="reference",
    )
    assert replay.ok
    assert replay.payload["status"] == "already_imported"
    connection = sqlite3.connect(catalog)
    try:
        file_count = connection.execute(
            "SELECT COUNT(*) FROM files WHERE volume_id = 'rdh-e2e'"
        ).fetchone()[0]
        manifest_count = connection.execute(
            "SELECT COUNT(*) FROM dataset_manifests WHERE manifest_id = ?",
            (manifest["manifest_id"],),
        ).fetchone()[0]
    finally:
        connection.close()
    assert file_count == 1
    assert manifest_count == 1
    # 参照模式不复制原始数据到 DBAS 项目根。
    assert not list(dbas_project.rglob("*.nc"))
