"""交接测试的共享样例：真实临时文件 + 与前端视图同形的 detail 负载。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest


class FakeContext:
    """只实现交接服务用到的属性（不是 Mock：行为固定、可断言）。"""

    def __init__(self, storage_root: Path, data_root: Path) -> None:
        self.storage_root = storage_root
        self.ai_home = storage_root / "ai"
        self._data_root = data_root
        self.bus: Any = None

    def default_data_root(self, **_kwargs: object) -> str:
        return str(self._data_root)

    def progress_bus(self) -> Any:
        if self.bus is None:
            from researchdatahub.progress import EventBroker

            self.bus = EventBroker()
        return self.bus


def cloud_fixture(
    tmp_path: Path, *, integrity: str = "PASSED", deleted: bool = False
) -> tuple[FakeContext, dict[str, Any]]:
    storage_root = tmp_path / "state"
    data_root = tmp_path / "data"
    (data_root / "era5" / "2010").mkdir(parents=True)
    payload = b"clwc-ciwc-crwc-cswc" * 10
    target = data_root / "era5" / "2010" / "e5.1-cloud-2010-05.nc"
    target.write_bytes(payload)
    checksum = "sha256:" + hashlib.sha256(payload).hexdigest()
    detail: dict[str, Any] = {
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
    return FakeContext(storage_root, data_root), detail


def patch_detail(monkeypatch: pytest.MonkeyPatch, detail: dict[str, Any]) -> None:
    monkeypatch.setattr(
        "researchdatahub.api.task_view.view_detail",
        lambda _context, _view_id: detail,
    )
