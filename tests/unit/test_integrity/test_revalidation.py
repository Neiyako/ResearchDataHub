"""下载后重新验证与失败文件重试（第三轮 §2.5 / §2.6）。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.conftest import make_request
from tests.unit.test_scheduler.support import make_https_asset, sha256_checksum

from researchdatahub.config.models import IntegrityConfig, ManifestConfig
from researchdatahub.core.models import (
    AccessRoute,
    AcquisitionTask,
    Checksum,
    FileRecord,
    IntegrityCheckKind,
)
from researchdatahub.core.state import TaskState, transition
from researchdatahub.integrity.checker import IntegrityChecker
from researchdatahub.integrity.revalidation import requeue_failed_tasks, revalidate_request
from researchdatahub.manifest.connection import ManifestConnectionFactory
from researchdatahub.manifest.repository import SqliteManifestRepository

NOW = datetime(2026, 11, 4, 12, 0, 0, tzinfo=UTC)
DATA = b"revalidate-bytes" * 32


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqliteManifestRepository]:
    factory = ManifestConnectionFactory(tmp_path / "manifest.db", config=ManifestConfig())
    factory.initialize()
    repository = SqliteManifestRepository(factory)
    try:
        yield repository
    finally:
        repository.close()


@pytest.fixture
def checker() -> IntegrityChecker:
    return IntegrityChecker(
        IntegrityConfig(
            default_checks=[
                IntegrityCheckKind.SIZE_MATCH,
                IntegrityCheckKind.CHECKSUM_MATCH,
            ]
        )
    )


class _Server:
    def url(self, path: str) -> str:
        return f"https://example.invalid{path}"

    def add(self, path: str, resource: object) -> None:
        return None


def _seed(
    repo: SqliteManifestRepository,
    tmp_path: Path,
    *,
    request_id: str = "req-reval",
    task_state: TaskState = TaskState.COMPLETED,
) -> tuple[AcquisitionTask, Path]:
    request = make_request(
        request_id=request_id,
        preferred_sources=["ncar"],
        checks=[IntegrityCheckKind.SIZE_MATCH, IntegrityCheckKind.CHECKSUM_MATCH],
    )
    repo.save_request(request)
    asset = make_https_asset(_Server(), path="/ncar/a.dat", data=DATA, source_id="ncar")  # type: ignore[arg-type]
    repo.save_asset(asset)
    task = AcquisitionTask(
        task_id=f"task-{request_id}",
        plan_id=f"plan-{request_id}",
        request_id=request_id,
        asset=asset,
        state=task_state,
        max_attempts=1,
    )
    repo.save_task(task)
    payload = tmp_path / "a.dat"
    payload.write_bytes(DATA)
    repo.save_file_record(
        FileRecord(
            file_id=f"file-{request_id}",
            task_id=task.task_id,
            dataset_id=asset.dataset_id,
            source_id=asset.source_id,
            access_route=AccessRoute.HTTPS,
            origin_uri=asset.origin_uri,
            local_path=str(payload),
            size_bytes=len(DATA),
            checksum=Checksum(value=sha256_checksum(DATA)),
            retrieved_at=NOW,
        )
    )
    return task, payload


def test_revalidation_passes_for_intact_file(
    repo: SqliteManifestRepository, checker: IntegrityChecker, tmp_path: Path
) -> None:
    _seed(repo, tmp_path)
    result = revalidate_request(repo, checker, request_ids=["req-reval"])
    assert result.passed == 1
    assert result.failed == 0
    assert "通过完整性验证" in result.as_dict()["conclusion"]
    reports = repo.list_integrity_reports(task_id="task-req-reval")
    assert len(reports) == 1
    assert reports[0].checker_id == "revalidation-v1"


def test_revalidation_detects_truncation(
    repo: SqliteManifestRepository, checker: IntegrityChecker, tmp_path: Path
) -> None:
    _, payload = _seed(repo, tmp_path)
    payload.write_bytes(DATA[:10])
    result = revalidate_request(repo, checker, request_ids=["req-reval"])
    assert result.failed == 1
    reports = repo.list_integrity_reports(task_id="task-req-reval")
    assert reports[0].status.value == "failed"


def test_revalidation_marks_missing_file(
    repo: SqliteManifestRepository, checker: IntegrityChecker, tmp_path: Path
) -> None:
    _, payload = _seed(repo, tmp_path)
    payload.unlink()
    result = revalidate_request(repo, checker, request_ids=["req-reval"])
    assert result.failed == 1
    assert result.files[0].missing is True
    assert "exists" in result.files[0].failures[0]


def test_revalidation_appends_without_deleting_history(
    repo: SqliteManifestRepository, checker: IntegrityChecker, tmp_path: Path
) -> None:
    _seed(repo, tmp_path)
    revalidate_request(repo, checker, request_ids=["req-reval"])
    revalidate_request(repo, checker, request_ids=["req-reval"])
    assert len(repo.list_integrity_reports(task_id="task-req-reval")) == 2


def test_requeue_creates_new_task_and_keeps_original(
    repo: SqliteManifestRepository, tmp_path: Path
) -> None:
    task, _ = _seed(repo, tmp_path, task_state=TaskState.RUNNING)
    failed = transition(task, TaskState.FAILED, reason="boom", now=NOW, error="boom")
    repo.save_task(failed, expected_state=TaskState.RUNNING)

    created = requeue_failed_tasks(repo, task_ids=[task.task_id])
    assert len(created) == 1
    new_task = repo.load_task(created[0])
    assert new_task.state is TaskState.QUEUED
    assert new_task.request_id == task.request_id
    assert new_task.plan_id == task.plan_id
    assert new_task.attempt == 0
    # 原任务保持终态，审计链不被改写
    assert repo.load_task(task.task_id).state is TaskState.FAILED


def test_requeue_ignores_completed_tasks(
    repo: SqliteManifestRepository, tmp_path: Path
) -> None:
    task, _ = _seed(repo, tmp_path)
    assert requeue_failed_tasks(repo, task_ids=[task.task_id]) == []


def test_requeue_ids_are_unique(
    repo: SqliteManifestRepository, tmp_path: Path
) -> None:
    task, _ = _seed(repo, tmp_path, task_state=TaskState.RUNNING)
    failed = transition(task, TaskState.FAILED, reason="boom", now=NOW, error="boom")
    repo.save_task(failed, expected_state=TaskState.RUNNING)
    first = requeue_failed_tasks(repo, task_ids=[task.task_id])
    # 让第一个重试任务也失败，再次重试必然得到不同 ID
    retry_task = repo.load_task(first[0])
    retry_failed = transition(
        retry_task, TaskState.RUNNING, reason="retry", now=NOW, worker_id="w1"
    )
    repo.save_task(retry_failed, expected_state=TaskState.QUEUED)
    retry_failed = transition(
        retry_failed, TaskState.FAILED, reason="boom", now=NOW, error="boom"
    )
    repo.save_task(retry_failed, expected_state=TaskState.RUNNING)
    second = requeue_failed_tasks(repo, task_ids=[first[0]])
    assert second
    assert second[0] != first[0]
