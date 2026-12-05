"""用户级下载任务视图：标题、状态、分组与详情（第三轮 §1）。

只用真实 SQLite（``tmp_path``）与真实契约对象；不 Mock 仓储。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.conftest import make_file_record, make_integrity_report, make_request
from tests.unit.test_scheduler.support import make_https_asset, sha256_checksum

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppContext, AppSettings, build_context
from researchdatahub.api.task_view import collect_views, derive_title, view_detail
from researchdatahub.core.models import (
    AcquisitionTask,
    IntegrityReport,
    IntegrityStatus,
)
from researchdatahub.core.state import TaskState

NOW = datetime(2026, 11, 4, 12, 0, 0, tzinfo=UTC)
PAYLOAD = b"era5-bytes" * 16


@pytest.fixture
def context(tmp_path: Path) -> AppContext:
    return build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )


@pytest.fixture
def client(context: AppContext) -> TestClient:
    return TestClient(create_app(context=context, require_local_key=False))


def _asset(tmp_path: Path, *, source_id: str = "ncar", name: str = "era5_clwc_2010.nc"):
    class _FakeServer:
        def url(self, path: str) -> str:
            return f"https://example.invalid{path}"

        def add(self, path: str, resource: object) -> None:
            return None

    return make_https_asset(
        _FakeServer(),  # type: ignore[arg-type]
        path=f"/{source_id}/{name}",
        data=PAYLOAD,
        source_id=source_id,
        asset_id=f"asset-{source_id}-{name}".lower().replace(".", "-"),
    )


def _seed(
    context: AppContext,
    tmp_path: Path,
    *,
    plan_id: str,
    versions: tuple[tuple[str, dict[str, TaskState]], ...],
) -> list[AcquisitionTask]:
    """写入一份计划的多版请求与任务，返回全部任务。"""
    repo = context.repository()
    tasks: list[AcquisitionTask] = []
    try:
        for index, (request_id, states) in enumerate(versions):
            request = make_request(
                request_id=request_id,
                preferred_sources=["ncar"],
                extensions={
                    "rdh.plan_id": plan_id,
                    "rdh.storage_root": str(tmp_path / "data"),
                },
            )
            repo.save_request(request)
            for position, (name, state) in enumerate(states.items()):
                asset = _asset(tmp_path, name=name)
                repo.save_asset(asset)
                task = AcquisitionTask(
                    task_id=f"task-{plan_id}-{index}-{position}",
                    plan_id=f"acq-{plan_id}",
                    request_id=request_id,
                    asset=asset,
                    state=state,
                    max_attempts=1,
                )
                repo.save_task(task)
                tasks.append(task)
    finally:
        repo.close()
    return tasks


def test_raw_plan_without_studio_extension_counts_files_and_integrity(
    context: AppContext, tmp_path: Path
) -> None:
    """CLI/直接执行的计划没有 ``rdh.plan_id`` 时，文件与验证仍必须归入同一视图。"""
    repo = context.repository()
    try:
        request = make_request(
            request_id="req-raw-cloud",
            preferred_sources=["ncar"],
            extensions={"rdh.storage_root": str(tmp_path / "data")},
        )
        repo.save_request(request)
        asset = _asset(tmp_path, name="raw_cloud.nc")
        repo.save_asset(asset)
        task = AcquisitionTask(
            task_id="task-raw-cloud",
            plan_id="acq-raw-cloud",
            request_id=request.request_id,
            asset=asset,
            state=TaskState.COMPLETED,
            max_attempts=1,
        )
        repo.save_task(task)
        target = tmp_path / "data" / "raw_cloud.nc"
        target.parent.mkdir(parents=True)
        target.write_bytes(PAYLOAD)
        record = make_file_record(
            file_id="file-raw-cloud",
            task_id=task.task_id,
            dataset_id=asset.dataset_id,
            size_bytes=len(PAYLOAD),
            checksum={"value": sha256_checksum(PAYLOAD)},
            local_path=str(target),
        )
        repo.save_file_record(record)
        repo.save_integrity_report(
            make_integrity_report(
                report_id="report-raw-cloud",
                task_id=task.task_id,
                file_id="file-raw-cloud",
                status=IntegrityStatus.PASSED,
            )
        )
    finally:
        repo.close()

    views = collect_views(context)
    assert len(views) == 1
    view = views[0]
    assert view.view_id == "acq-raw-cloud"
    assert view.completed_files == 1
    assert view.completed_bytes == len(PAYLOAD)
    assert view.integrity["passed"] == 1
    assert view.integrity["checked_at"] is not None


def test_title_prefers_product_variables_and_years() -> None:
    title, description = derive_title(
        {
            "product": "ERA5",
            "variables": [{"name": "clwc"}, {"name": "ciwc"}, {"name": "crwc"}],
            "temporal_coverage": {
                "start": "2010-01-01T00:00:00+00:00",
                "end": "2013-01-01T00:00:00+00:00",
            },
        },
        "era5-pressure-levels",
    )
    assert title.startswith("ERA5 2010年1月-2012年12月数据（变量：clwc, ciwc 等 3 个变量）")
    assert "crwc" in description


def test_plan_versions_collapse_into_a_single_view(context: AppContext, tmp_path: Path) -> None:
    _seed(
        context,
        tmp_path,
        plan_id="plan-x",
        versions=(
            ("plan-x-v1", {"a.nc": TaskState.COMPLETED}),
            ("plan-x-v2", {"b.nc": TaskState.COMPLETED}),
        ),
    )
    views = collect_views(context)
    assert len(views) == 1
    view = views[0]
    assert view.view_id == "plan-x"
    assert view.task_count == 2
    assert view.completed_files == 2
    assert view.status == "COMPLETED"
    assert view.dataset_id == "era5-pressure-levels"
    assert view.source_ids == ("ncar",)


def test_failed_files_produce_completed_with_issues(context: AppContext, tmp_path: Path) -> None:
    _seed(
        context,
        tmp_path,
        plan_id="plan-y",
        versions=(
            (
                "plan-y-v1",
                {
                    "ok.nc": TaskState.COMPLETED,
                    "bad.nc": TaskState.FAILED,
                    "quarantined.nc": TaskState.QUARANTINED,
                },
            ),
        ),
    )
    view = collect_views(context)[0]
    assert view.status == "COMPLETED_WITH_ISSUES"
    assert view.failed_files == 1
    assert view.quarantined_files == 1


def test_archived_views_are_hidden_by_default(context: AppContext, tmp_path: Path) -> None:
    tasks = _seed(
        context,
        tmp_path,
        plan_id="plan-z",
        versions=(("plan-z-v1", {"a.nc": TaskState.COMPLETED}),),
    )
    repo = context.repository()
    try:
        repo.set_archived([task.task_id for task in tasks], archived=True)
    finally:
        repo.close()
    assert collect_views(context) == []
    assert len(collect_views(context, include_archived=True)) == 1


def test_detail_reports_files_and_integrity(context: AppContext, tmp_path: Path) -> None:
    tasks = _seed(
        context,
        tmp_path,
        plan_id="plan-d",
        versions=(("plan-d-v1", {"a.nc": TaskState.COMPLETED}),),
    )
    payload = tmp_path / "a.nc"
    payload.write_bytes(PAYLOAD)
    repo = context.repository()
    try:
        from researchdatahub.core.models import AccessRoute, Checksum, FileRecord

        task = tasks[0]
        repo.save_file_record(
            FileRecord(
                file_id="file-a",
                task_id=task.task_id,
                dataset_id=task.asset.dataset_id,
                source_id=task.asset.source_id,
                access_route=AccessRoute.HTTPS,
                origin_uri=task.asset.origin_uri,
                local_path=str(payload),
                size_bytes=len(PAYLOAD),
                checksum=Checksum(value=sha256_checksum(PAYLOAD)),
                retrieved_at=NOW,
            )
        )
        repo.save_integrity_report(
            IntegrityReport(
                report_id="rep-a",
                task_id=task.task_id,
                file_id="file-a",
                status=IntegrityStatus.PASSED,
                checks=[],
                checked_at=NOW,
            )
        )
    finally:
        repo.close()

    detail = view_detail(context, "plan-d")
    assert detail is not None
    assert len(detail["files"]) == 1
    assert detail["files"][0]["integrity"]["status"] == "passed"
    assert detail["storage"]["root"] == str(tmp_path / "data")
    assert view_detail(context, "plan-missing") is None


def test_routes_expose_views_and_404(client: TestClient, context: AppContext, tmp_path) -> None:
    _seed(
        context,
        tmp_path,
        plan_id="plan-r",
        versions=(("plan-r-v1", {"a.nc": TaskState.COMPLETED}),),
    )
    listed = client.get("/api/downloads/views")
    assert listed.status_code == 200
    views = listed.json()["views"]
    assert [item["view_id"] for item in views] == ["plan-r"]
    assert views[0]["status_label"] == "下载完成"

    detail = client.get("/api/downloads/views/plan-r")
    assert detail.status_code == 200
    assert detail.json()["view"]["view_id"] == "plan-r"

    missing = client.get("/api/downloads/views/plan-nope")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"]


def test_cleanup_dry_run_and_root_guard(context: AppContext, tmp_path: Path) -> None:
    """清理文件必须先预演，并且只删允许根目录内的文件。"""
    from researchdatahub.api.downloads_service import cleanup_files
    from researchdatahub.core.models import AccessRoute, Checksum, FileRecord

    tasks = _seed(
        context,
        tmp_path,
        plan_id="plan-clean",
        versions=(("plan-clean-v1", {"a.nc": TaskState.COMPLETED}),),
    )
    outside = tmp_path / "outside.nc"
    outside.write_bytes(PAYLOAD)
    inside_root = tmp_path / "data" / "raw"
    inside_root.mkdir(parents=True)
    inside = inside_root / "inside.nc"
    inside.write_bytes(PAYLOAD)

    repo = context.repository()
    try:
        for index, path in enumerate((outside, inside)):
            repo.save_file_record(
                FileRecord(
                    file_id=f"file-clean-{index}",
                    task_id=tasks[0].task_id,
                    dataset_id=tasks[0].asset.dataset_id,
                    source_id=tasks[0].asset.source_id,
                    access_route=AccessRoute.HTTPS,
                    origin_uri=tasks[0].asset.origin_uri,
                    local_path=str(path),
                    size_bytes=len(PAYLOAD),
                    checksum=Checksum(value=sha256_checksum(PAYLOAD)),
                    retrieved_at=NOW,
                )
            )
    finally:
        repo.close()

    preview = cleanup_files(context, "plan-clean", confirm=False)
    assert preview["dry_run"] is True
    assert preview["files"] == 2
    assert outside.exists()

    result = cleanup_files(context, "plan-clean", confirm=True)
    assert result["dry_run"] is False
    assert inside.exists() is False
    assert outside.exists() is True
    assert any("不在允许清理的存储根内" in item for item in result["failed"])
