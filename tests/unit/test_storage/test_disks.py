"""磁盘发现与选择器后端：真实枚举、容量字段、目录越界防护。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from researchdatahub.storage import disks as disks_module
from researchdatahub.storage.disks import (
    STATUS_ONLINE,
    STATUS_UNAVAILABLE,
    DiskInfo,
    browse_disk,
    create_disk_directory,
    disk_from_id,
    list_disks,
    probe_disk,
)


def _fake_disk(root: Path, *, disk_id: str = "disk-test") -> DiskInfo:
    total = 10 * 1024**3
    free = 6 * 1024**3
    return DiskInfo(
        disk_id=disk_id,
        name="Test Volume",
        label="Test Volume",
        mount_point=str(root),
        total_bytes=total,
        used_bytes=total - free,
        free_bytes=free,
        filesystem="apfs",
        kind="external",
        writable=True,
        status=STATUS_ONLINE,
        is_system=False,
        external=True,
        removable=False,
        suggested_path=str(root / "ResearchData"),
    )


def test_real_disk_enumeration_returns_capacity_and_status() -> None:
    found = list_disks()
    assert found, "至少应发现系统盘"
    system = next(disk for disk in found if disk.is_system)
    expected_mount = (
        Path(os.environ.get("SYSTEMDRIVE", "C:") + "\\") if os.name == "nt" else Path("/")
    )
    assert Path(system.mount_point) == expected_mount
    assert system.total_bytes
    assert system.total_bytes > 0
    assert system.free_bytes is not None
    assert system.free_bytes >= 0
    assert system.status in {STATUS_ONLINE, "READ_ONLY", "PERMISSION_DENIED"}
    payload = system.as_dict()
    assert payload["used_ratio"] is not None
    assert 0 <= payload["used_ratio"] <= 1
    assert payload["suggested_path"]


def test_unknown_disk_is_reported_as_unavailable() -> None:
    assert disk_from_id("disk-does-not-exist") is None
    probe = probe_disk("disk-does-not-exist")
    assert probe["status"] == STATUS_UNAVAILABLE


def test_browse_rejects_parent_escape_and_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "volume"
    root.mkdir()
    (root / "data").mkdir()
    (root / "data" / "inner").mkdir()
    (root / "data" / "a.nc").write_bytes(b"x")
    fake = _fake_disk(root)
    monkeypatch.setattr(disks_module, "disk_from_id", lambda _disk_id: fake)

    inside = browse_disk(fake.disk_id, str(root / "data"))
    assert inside["disk_id"] == fake.disk_id
    assert {entry["name"] for entry in inside["entries"]} == {"inner"}

    escaped = browse_disk(fake.disk_id, str(root / ".."))
    assert escaped["status"] == "INVALID_PATH"
    assert "不在所选磁盘内" in escaped["error"]

    link = root / "escape"
    link.symlink_to(tmp_path, target_is_directory=True)
    linked = browse_disk(fake.disk_id, str(link))
    assert linked["status"] == "INVALID_PATH"


def test_create_directory_is_confined_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "volume"
    root.mkdir()
    fake = _fake_disk(root)
    monkeypatch.setattr(disks_module, "disk_from_id", lambda _disk_id: fake)

    created = create_disk_directory(fake.disk_id, str(root), "ResearchData")
    assert created["created"] is True
    assert (root / "ResearchData").is_dir()

    bad_name = create_disk_directory(fake.disk_id, str(root), "../outside")
    assert bad_name["ok"] is False
    assert bad_name["created"] is False
    assert bad_name["status"] == "INVALID_PATH"

    outside = create_disk_directory(fake.disk_id, str(tmp_path), "nope")
    assert outside["ok"] is False
    assert outside["status"] == "INVALID_PATH"


def test_probe_reports_writable_volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "volume"
    root.mkdir()
    fake = _fake_disk(root)
    monkeypatch.setattr(disks_module, "disk_from_id", lambda _disk_id: fake)
    probe = probe_disk(fake.disk_id, required_bytes=1024)
    assert probe["status"] in {"VALID", "NOT_EXISTS"}
    assert probe["disk_id"] == fake.disk_id
    assert probe["mount_point"] == str(root)


def test_statvfs_is_optional_when_platform_lacks_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(disks_module.os, "statvfs", raising=False)
    assert disks_module._statvfs(tmp_path) is None
