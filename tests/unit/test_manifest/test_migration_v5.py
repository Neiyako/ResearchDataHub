"""schema v4 → v5：事件日志与 DBAS 交接表增量迁移，旧数据不丢。"""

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
def v4_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "manifest.db"
    monkeypatch.setattr(schema_module, "MIGRATIONS", MIGRATIONS[:4])
    monkeypatch.setattr(schema_module, "SCHEMA_VERSION", 4)
    monkeypatch.setattr(connection_module, "MIGRATIONS", MIGRATIONS[:4])
    monkeypatch.setattr(connection_module, "SCHEMA_VERSION", 4)
    factory = ManifestConnectionFactory(db_path)
    factory.initialize()
    assert read_schema_version(factory.connect()) == 4
    repository = SqliteManifestRepository(factory)
    try:
        seed_queued_task(repository, task_id="task-v4")
    finally:
        repository.close()
    return db_path


def test_v4_upgrades_to_v5_without_losing_tasks(
    v4_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    factory = ManifestConnectionFactory(v4_database)
    factory.initialize()
    assert read_schema_version(factory.connect()) == SCHEMA_VERSION
    repository = SqliteManifestRepository(factory)
    try:
        assert repository.load_task("task-v4").state.value == "QUEUED"
    finally:
        repository.close()


def test_v5_adds_event_and_handoff_tables(
    v4_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    factory = ManifestConnectionFactory(v4_database)
    factory.initialize()
    connection = sqlite3.connect(v4_database)
    try:
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        event_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(progress_events)")
        }
        handoff_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(dbas_imports)")
        }
    finally:
        connection.close()
    assert {"progress_events", "dbas_imports"} <= tables
    assert {
        "sequence",
        "event_id",
        "event_type",
        "task_id",
        "plan_id",
        "source_id",
        "payload_json",
    } <= event_columns
    assert {
        "import_id",
        "view_id",
        "manifest_id",
        "state",
        "remote_dataset_id",
        "files_verified",
        "attempts",
    } <= handoff_columns
