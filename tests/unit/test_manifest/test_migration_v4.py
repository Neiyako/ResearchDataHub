"""schema v3 → v4 的向前兼容迁移：旧库可直接升级且不丢数据（第三轮 §7）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from tests.unit.test_manifest.helpers import seed_queued_task

import researchdatahub.manifest.connection as connection_module
import researchdatahub.manifest.schema as schema_module
from researchdatahub.manifest.connection import ManifestConnectionFactory, read_schema_version
from researchdatahub.manifest.repository import SqliteManifestRepository
from researchdatahub.manifest.schema import MIGRATIONS, SCHEMA_VERSION


@pytest.fixture
def v3_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """用只含 v1–v3 的迁移表建出一个"旧库"。"""
    db_path = tmp_path / "manifest.db"
    monkeypatch.setattr(schema_module, "MIGRATIONS", MIGRATIONS[:3])
    monkeypatch.setattr(schema_module, "SCHEMA_VERSION", 3)
    monkeypatch.setattr(connection_module, "MIGRATIONS", MIGRATIONS[:3])
    monkeypatch.setattr(connection_module, "SCHEMA_VERSION", 3)
    factory = ManifestConnectionFactory(db_path)
    factory.initialize()
    assert read_schema_version(factory.connect()) == 3

    repository = SqliteManifestRepository(factory)
    try:
        seed_queued_task(repository, task_id="task-legacy")
    finally:
        repository.close()
    return db_path


def test_v3_upgrades_to_v4_without_losing_history(
    v3_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 恢复真实迁移表（模拟升级到新版本程序后再打开同一个库）
    monkeypatch.undo()
    factory = ManifestConnectionFactory(v3_database)
    factory.initialize()

    assert read_schema_version(factory.connect()) == SCHEMA_VERSION
    repository = SqliteManifestRepository(factory)
    try:
        task = repository.load_task("task-legacy")
        assert task.state.value == "QUEUED"
    finally:
        repository.close()


def test_v4_adds_archive_and_cleanup_columns(
    v3_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    factory = ManifestConnectionFactory(v3_database)
    factory.initialize()
    connection = sqlite3.connect(v3_database)
    try:
        task_columns = {row[1] for row in connection.execute("PRAGMA table_info(tasks)")}
        file_columns = {row[1] for row in connection.execute("PRAGMA table_info(files)")}
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    finally:
        connection.close()
    assert "archived_at" in task_columns
    assert "deleted_at" in file_columns
    assert "source_runtime" in tables


def test_archive_and_source_runtime_roundtrip(tmp_path: Path) -> None:
    factory = ManifestConnectionFactory(tmp_path / "manifest.db")
    factory.initialize()
    repository = SqliteManifestRepository(factory)
    try:
        seed_queued_task(repository, task_id="task-a")
        assert repository.set_archived(["task-a"], archived=True) == 1
        assert repository.archived_task_ids() == ["task-a"]
        assert [task.task_id for task in repository.list_tasks()] == []
        assert [task.task_id for task in repository.list_tasks(include_archived=True)] == ["task-a"]
        assert repository.set_archived(["task-a"], archived=False) == 1

        repository.set_source_paused("cds", paused=True)
        rows = repository.source_runtime()
        assert rows["cds"]["paused"] is True
        repository.set_source_paused("cds", paused=False, health="HEALTHY")
        rows = repository.source_runtime()
        assert rows["cds"]["paused"] is False
        assert rows["cds"]["health"] == "HEALTHY"
    finally:
        repository.close()
