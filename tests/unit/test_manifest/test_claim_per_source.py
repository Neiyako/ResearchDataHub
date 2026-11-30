"""按数据源限流：同一来源的在途任务不超过 ``per_source_limit``，不同来源互不阻塞。"""

from __future__ import annotations

import pytest
from tests.conftest import FIXED_NOW, make_asset, make_source_metadata
from tests.unit.test_manifest.helpers import seed_queued_task

from researchdatahub.core.errors import ManifestError
from researchdatahub.manifest.repository import SqliteManifestRepository

LEASE = 60


def _seed(repo: SqliteManifestRepository, task_id: str, source_id: str) -> None:
    seed_queued_task(
        repo,
        task_id=task_id,
        request_id=f"req-{task_id}",
        asset=make_asset(
            source_id=source_id,
            asset_id=f"asset-{task_id}",
            file_name=f"{task_id}.nc",
            metadata=make_source_metadata(source_id=source_id),
        ),
    )


def _claim(repo: SqliteManifestRepository, *, limit: int, per_source: int | None):
    return repo.claim_tasks(
        owner="worker-1",
        limit=limit,
        now=FIXED_NOW,
        lease_seconds=LEASE,
        per_source_limit=per_source,
    )


def test_one_slot_per_source_claims_one_each(repo: SqliteManifestRepository) -> None:
    _seed(repo, "ncar-1", "ncar")
    _seed(repo, "ncar-2", "ncar")
    _seed(repo, "cds-1", "cds")
    _seed(repo, "cds-2", "cds")

    claimed = _claim(repo, limit=10, per_source=1)
    assert len(claimed) == 2
    assert {task.asset.source_id for task in claimed} == {"ncar", "cds"}


def test_saturated_source_blocks_further_claims(repo: SqliteManifestRepository) -> None:
    _seed(repo, "ncar-1", "ncar")
    _seed(repo, "ncar-2", "ncar")

    assert len(_claim(repo, limit=10, per_source=1)) == 1
    # 该来源已有 1 个 RUNNING，达到上限；第二个任务不能被领取。
    assert _claim(repo, limit=10, per_source=1) == []


def test_limit_of_two_allows_two_per_source(repo: SqliteManifestRepository) -> None:
    _seed(repo, "ncar-1", "ncar")
    _seed(repo, "ncar-2", "ncar")
    _seed(repo, "ncar-3", "ncar")

    claimed = _claim(repo, limit=10, per_source=2)
    assert len(claimed) == 2
    assert all(task.asset.source_id == "ncar" for task in claimed)


def test_unlimited_when_not_configured(repo: SqliteManifestRepository) -> None:
    _seed(repo, "ncar-1", "ncar")
    _seed(repo, "ncar-2", "ncar")
    assert len(_claim(repo, limit=10, per_source=None)) == 2


def test_invalid_limit_is_rejected(repo: SqliteManifestRepository) -> None:
    with pytest.raises(ManifestError):
        _claim(repo, limit=10, per_source=0)


def test_saturated_source_does_not_starve_other_sources(
    repo: SqliteManifestRepository,
) -> None:
    """limit=1 的 worker 抽到饱和来源时必须继续找下一个来源，而不是空手退出。"""
    seed_queued_task(
        repo,
        task_id="ncar-high-1",
        priority="critical",
        request_id="req-ncar-high-1",
        asset=make_asset(
            source_id="ncar",
            asset_id="asset-ncar-high-1",
            file_name="ncar-high-1.nc",
            metadata=make_source_metadata(source_id="ncar"),
        ),
    )
    seed_queued_task(
        repo,
        task_id="ncar-high-2",
        priority="critical",
        request_id="req-ncar-high-2",
        asset=make_asset(
            source_id="ncar",
            asset_id="asset-ncar-high-2",
            file_name="ncar-high-2.nc",
            metadata=make_source_metadata(source_id="ncar"),
        ),
    )
    _seed(repo, "cds-low", "cds")

    first = _claim(repo, limit=1, per_source=1)
    assert [task.asset.source_id for task in first] == ["ncar"]
    second = _claim(repo, limit=1, per_source=1)
    assert [task.asset.source_id for task in second] == ["cds"]
