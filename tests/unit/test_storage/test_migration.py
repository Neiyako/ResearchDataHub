"""安全迁移：dry-run、校验和不一致拒绝、活动任务阻断、失败回滚。"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from researchdatahub.core.errors import RdhError
from researchdatahub.core.models import AccessRoute, Checksum, FileRecord
from researchdatahub.manifest.connection import ManifestConnectionFactory
from researchdatahub.storage.migration import migrate_request


class FakeRepository:
    def __init__(self, records: list[FileRecord]) -> None:
        self._records = records
        self.relocated: list[tuple[str, str]] = []

    def list_file_records(self, *, request_id: str | None = None):
        return iter(self._records)

    def relocate_file(self, file_id: str, *, new_path: str) -> None:
        self.relocated.append((file_id, new_path))

    def close(self) -> None:
        return None


class FakeContext:
    def __init__(
        self, factory: ManifestConnectionFactory, root: Path, repo: FakeRepository
    ) -> None:
        self.factory = factory
        self.storage_root = root
        self._repo = repo

    def repository(self) -> FakeRepository:
        return self._repo


def _record(path: Path, body: bytes, algorithm: str = "sha256") -> FileRecord:
    if algorithm == "md5":
        value = "md5:" + hashlib.md5(body).hexdigest()
    else:
        value = "sha256:" + hashlib.sha256(body).hexdigest()
    return _record_with_checksum(path, body, value)


def _record_with_checksum(path: Path, body: bytes, value: str) -> FileRecord:
    return FileRecord(
        file_id="file-0001",
        task_id="task-0001",
        dataset_id="mock-dataset",
        source_id="mock",
        access_route=AccessRoute.HTTPS,
        origin_uri="https://example.invalid/f.nc",
        local_path=str(path),
        size_bytes=len(body),
        checksum=Checksum(value=value),
        retrieved_at=datetime.now(UTC),
    )


@pytest.fixture
def context(tmp_path: Path) -> tuple[FakeContext, Path, bytes]:
    factory = ManifestConnectionFactory(tmp_path / "manifest.db")
    factory.initialize()
    root = tmp_path / "rdh"
    source = root / "raw" / "mock-dataset" / "mock_clwc.nc"
    source.parent.mkdir(parents=True)
    body = b"migrate-me-" * 128
    source.write_bytes(body)
    repo = FakeRepository([_record(source, body)])
    return FakeContext(factory, root, repo), source, body


def test_dry_run_does_not_touch_files(context) -> None:
    ctx, source, body = context
    target_root = source.parents[3] / "new-root"
    report = migrate_request(ctx, request_id="req-1", target_root=str(target_root), dry_run=True)
    assert report.ok
    assert report.moved == 1
    assert source.read_bytes() == body
    assert not target_root.exists()


def test_real_migration_copies_verifies_and_updates(context) -> None:
    ctx, source, body = context
    target_root = source.parents[3] / "new-root"
    report = migrate_request(ctx, request_id="req-1", target_root=str(target_root), dry_run=False)
    assert report.ok, report.as_dict()
    target = Path(report.items[0].target_path)
    assert target.is_file()
    assert target.read_bytes() == body
    assert not source.exists()
    assert ctx.repository().relocated == [("file-0001", str(target))]


def test_corrupted_source_is_refused(context) -> None:
    ctx, source, _body = context
    source.write_bytes(b"tampered")
    target_root = source.parents[3] / "new-root"
    report = migrate_request(ctx, request_id="req-1", target_root=str(target_root), dry_run=False)
    assert report.failed == 1
    assert report.moved == 0
    assert source.is_file(), "校验失败时源文件必须保留"
    assert not (Path(report.items[0].target_path)).exists()


def test_md5_checksum_is_verified(context) -> None:
    ctx, source, body = context
    record = _record(source, body, algorithm="md5")
    ctx.repository()._records = [record]
    target_root = source.parents[3] / "new-root"
    report = migrate_request(ctx, request_id="req-1", target_root=str(target_root), dry_run=False)
    assert report.ok, report.as_dict()
    assert Path(report.items[0].target_path).read_bytes() == body


def test_md5_mismatch_is_refused(context) -> None:
    ctx, source, body = context
    record = _record(source, b"different", algorithm="md5")
    ctx.repository()._records = [record]
    target_root = source.parents[3] / "new-root"
    report = migrate_request(ctx, request_id="req-1", target_root=str(target_root), dry_run=False)
    assert report.failed == 1
    assert source.read_bytes() == body


def test_existing_different_target_is_not_overwritten(context) -> None:
    ctx, source, body = context
    target_root = source.parents[3] / "new-root"
    target = target_root / source.relative_to(ctx.storage_root)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"OLD-EXISTING-DATA")
    report = migrate_request(ctx, request_id="req-1", target_root=str(target_root), dry_run=False)
    assert report.failed == 1
    assert report.moved == 0
    assert target.read_bytes() == b"OLD-EXISTING-DATA"
    assert source.read_bytes() == body
    assert not ctx.repository().relocated


def test_relocate_failure_rolls_back_only_new_copy(context, monkeypatch) -> None:
    ctx, source, body = context
    target_root = source.parents[3] / "new-root"

    def _boom(_file_id: str, *, new_path: str) -> None:
        raise RuntimeError("manifest db unavailable")

    monkeypatch.setattr(ctx.repository(), "relocate_file", _boom)
    report = migrate_request(ctx, request_id="req-1", target_root=str(target_root), dry_run=False)
    assert report.failed == 1
    assert report.moved == 0
    target = Path(report.items[0].target_path)
    assert not target.exists(), "回滚应删除本次新写入的副本"
    assert source.read_bytes() == body, "源文件必须保留"


def test_active_tasks_block_migration(context, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, source, _body = context
    monkeypatch.setattr(
        "researchdatahub.storage.migration._active_tasks", lambda _ctx, _rid: ["task-1"]
    )
    with pytest.raises(RdhError):
        migrate_request(
            ctx, request_id="req-1", target_root=str(source.parents[3] / "x"), dry_run=True
        )
