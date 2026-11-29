"""存储位置设置：结构化体检、优先级解析、目录浏览与创建（第三轮 §4）。"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from researchdatahub.core.errors import ConfigError
from researchdatahub.storage.settings import (
    STATUS_INSUFFICIENT_SPACE,
    STATUS_INVALID_PATH,
    STATUS_NOT_EXISTS,
    STATUS_READ_ONLY,
    STATUS_VALID,
    StorageSettings,
    browse_directory,
    create_directory,
    load_storage_settings,
    preview_structure,
    probe_directory,
    resolve_data_root,
    save_storage_settings,
)


def test_empty_path_is_invalid() -> None:
    assert probe_directory("")["status"] == STATUS_INVALID_PATH


def test_relative_path_is_rejected() -> None:
    result = probe_directory("data/era5")
    assert result["status"] == STATUS_INVALID_PATH
    assert "绝对路径" in str(result["detail"])


def test_existing_writable_directory_is_valid(tmp_path: Path) -> None:
    result = probe_directory(str(tmp_path))
    assert result["status"] == STATUS_VALID
    assert result["writable"] is True
    assert result["free_bytes"] is not None
    assert result["free_bytes"] > 0


def test_missing_directory_is_creatable(tmp_path: Path) -> None:
    target = tmp_path / "era5" / "2010"
    result = probe_directory(str(target))
    assert result["status"] == STATUS_NOT_EXISTS
    assert result["creatable"] is True
    assert not target.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows 不通过 chmod 表达只读目录")
def test_read_only_directory_is_reported(tmp_path: Path) -> None:
    target = tmp_path / "readonly"
    target.mkdir()
    target.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        result = probe_directory(str(target))
        assert result["status"] == STATUS_READ_ONLY
    finally:
        target.chmod(stat.S_IRWXU)


def test_insufficient_space_is_reported(tmp_path: Path) -> None:
    result = probe_directory(str(tmp_path), required_bytes=10**18)
    assert result["status"] == STATUS_INSUFFICIENT_SPACE


def test_resolve_prefers_override_then_project_then_global() -> None:
    settings = StorageSettings(default_root="/data/default", per_project={"era5": "/data/era5"})
    assert (
        resolve_data_root(settings, override="/data/task", project="era5", fallback="/x")
        == "/data/task"
    )
    assert resolve_data_root(settings, project="era5", fallback="/x") == "/data/era5"
    assert resolve_data_root(settings, fallback="/x") == "/data/default"
    assert resolve_data_root(StorageSettings(), fallback="/x") == "/x"


def test_settings_roundtrip_is_private(tmp_path: Path) -> None:
    saved = save_storage_settings(tmp_path, StorageSettings(default_root=str(tmp_path / "data")))
    assert saved.default_root == str(tmp_path / "data")
    path = tmp_path / "storage.json"
    assert path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_storage_settings(tmp_path).default_root == str(tmp_path / "data")


def test_corrupt_settings_fall_back_to_defaults(tmp_path: Path) -> None:
    (tmp_path / "storage.json").write_text("{not json", encoding="utf-8")
    assert load_storage_settings(tmp_path).default_root is None


def test_create_directory_creates_and_probes(tmp_path: Path) -> None:
    target = tmp_path / "new" / "root"
    result = create_directory(str(target))
    assert result["created"] is True
    assert result["status"] == STATUS_VALID
    assert target.is_dir()


def test_browse_lists_directories_only(tmp_path: Path) -> None:
    (tmp_path / "alpha").mkdir()
    (tmp_path / "beta").mkdir()
    (tmp_path / "note.txt").write_text("x", encoding="utf-8")
    (tmp_path / ".hidden").mkdir()
    result = browse_directory(str(tmp_path))
    assert result["error"] is None
    names = [entry["name"] for entry in result["entries"]]
    assert names == ["alpha", "beta"]


def test_browse_missing_directory_reports_error(tmp_path: Path) -> None:
    result = browse_directory(str(tmp_path / "nope"))
    assert result["entries"] == []
    assert result["error"]


def test_preview_structure_keeps_placeholders(tmp_path: Path) -> None:
    preview = preview_structure(
        str(tmp_path), dataset_dir_template="{dataset}/{variable}/{year}"
    )
    assert "<dataset>" in preview["example_directory"]
    assert preview["lines"][0] == str(tmp_path)


def test_saving_to_unwritable_location_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "mkdir", boom)
    with pytest.raises(ConfigError):
        save_storage_settings(tmp_path / "x", StorageSettings(default_root="/data"))
