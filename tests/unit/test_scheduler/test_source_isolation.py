"""数据源隔离执行：一个源的失败/暂停/熔断不得影响其它源（第三轮 §3.4 / §3.7）。

测试用真实的临时 SQLite、真实的本地 HTTP 服务器与真实存储后端；
只有"数据源适配器"用 :class:`StaticSource` 形状注入预置资产。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.conftest import make_request
from tests.unit.test_scheduler.support import make_https_asset, serve_bytes
from tests.unit.test_transfer.http_server import TransferTestServer

from researchdatahub.config.models import DefaultsConfig, RetryConfig
from researchdatahub.core.models import (
    AcquisitionPlan,
    AcquisitionTask,
    IntegrityCheckKind,
    SourceAsset,
)
from researchdatahub.core.state import TaskState
from researchdatahub.integrity.checker import IntegrityChecker
from researchdatahub.manifest.repository import SqliteManifestRepository
from researchdatahub.scheduler.source_isolation import (
    SourceExecutionRegistry,
    SourceIsolatedRunner,
)
from researchdatahub.storage.local import LocalStorageBackend
from researchdatahub.transfer.http import HttpTransportAdapter

NOW = datetime(2026, 11, 4, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def no_retry_config(config: DefaultsConfig) -> DefaultsConfig:
    """单次尝试：让失败立即变 FAILED，避免退避窗口让断言依赖时序。"""
    return config.model_copy(
        update={
            "retry": RetryConfig(
                max_attempts=1, backoff_seconds=0.001, backoff_max_seconds=0.002, jitter=0.0
            )
        }
    )


def _plan(
    repo: SqliteManifestRepository,
    *,
    plan_id: str,
    request_id: str,
    assets: Sequence[SourceAsset],
    max_attempts: int = 1,
) -> AcquisitionPlan:
    request = make_request(
        request_id=request_id,
        preferred_sources=sorted({asset.source_id for asset in assets}),
        max_sources=max(1, len({asset.source_id for asset in assets})),
        checks=[IntegrityCheckKind.SIZE_MATCH, IntegrityCheckKind.CHECKSUM_MATCH],
    )
    repo.save_request(request)
    tasks = []
    for index, asset in enumerate(assets):
        repo.save_asset(asset)
        tasks.append(
            AcquisitionTask(
                task_id=f"task-{plan_id}-{index}",
                plan_id=plan_id,
                request_id=request_id,
                asset=asset,
                state=TaskState.PLANNED,
                max_attempts=max_attempts,
            )
        )
    return AcquisitionPlan(plan_id=plan_id, request_id=request_id, tasks=tasks, generated_at=NOW)


def _runner(
    *,
    config: DefaultsConfig,
    repo_factory: Callable[[], SqliteManifestRepository],
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
    transport: HttpTransportAdapter,
    registry: SourceExecutionRegistry | None = None,
) -> SourceIsolatedRunner:
    return SourceIsolatedRunner(
        repo_factory=repo_factory,
        storage=storage,
        integrity=integrity,
        transports=[transport],
        config=config,
        registry=registry or SourceExecutionRegistry(),
        poll_interval_seconds=0.0,
    )


def test_one_source_failure_does_not_block_another(
    no_retry_config: DefaultsConfig,
    repo: SqliteManifestRepository,
    repo_factory: Callable[[], SqliteManifestRepository],
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
    transport: HttpTransportAdapter,
    server: TransferTestServer,
) -> None:
    """CDS 返回 500 时，NCAR 仍然把它自己的文件下完。"""
    good = b"ncar-payload" * 32
    serve_bytes(server, "/ncar/good.nc", good)
    server.add("/cds/broken-cds.nc", _failing_resource())

    ncar_asset = make_https_asset(server, path="/ncar/good.nc", data=good, source_id="ncar")
    cds_asset = make_https_asset(
        server, path="/cds/broken-cds.nc", data=b"x" * 64, source_id="cds", checksum=False
    )
    plan = _plan(repo, plan_id="plan-iso-1", request_id="req-iso-1", assets=[ncar_asset, cds_asset])
    registry = SourceExecutionRegistry()
    runner = _runner(
        config=no_retry_config,
        repo_factory=repo_factory,
        storage=storage,
        integrity=integrity,
        transport=transport,
        registry=registry,
    )
    runner.submit(plan)
    runner.run(plan_id=plan.plan_id)

    states = {task.task_id: repo.load_task(task.task_id).state.value for task in plan.tasks}
    assert states[plan.tasks[0].task_id] == "COMPLETED"
    assert states[plan.tasks[1].task_id] == "FAILED"


def test_paused_source_does_not_claim_but_others_do(
    no_retry_config: DefaultsConfig,
    repo: SqliteManifestRepository,
    repo_factory: Callable[[], SqliteManifestRepository],
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
    transport: HttpTransportAdapter,
    server: TransferTestServer,
) -> None:
    """暂停 CDS 后，CDS 的任务保持 QUEUED，而 NCAR 照常完成。"""
    good = b"ncar-only" * 16
    serve_bytes(server, "/ncar/only.nc", good)
    serve_bytes(server, "/cds/also-cds.nc", b"cds-bytes" * 8)

    ncar_asset = make_https_asset(server, path="/ncar/only.nc", data=good, source_id="ncar")
    cds_asset = make_https_asset(
        server, path="/cds/also-cds.nc", data=b"cds-bytes" * 8, source_id="cds"
    )
    repo.set_source_paused("cds", paused=True)
    plan = _plan(repo, plan_id="plan-iso-2", request_id="req-iso-2", assets=[ncar_asset, cds_asset])
    runner = _runner(
        config=no_retry_config,
        repo_factory=repo_factory,
        storage=storage,
        integrity=integrity,
        transport=transport,
    )
    runner.submit(plan)
    runner.run(plan_id=plan.plan_id)

    assert repo.load_task(plan.tasks[0].task_id).state.value == "COMPLETED"
    assert repo.load_task(plan.tasks[1].task_id).state.value == "QUEUED"


def test_circuit_breaker_stops_one_source_only(
    no_retry_config: DefaultsConfig,
    repo: SqliteManifestRepository,
    repo_factory: Callable[[], SqliteManifestRepository],
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
    transport: HttpTransportAdapter,
    server: TransferTestServer,
) -> None:
    """连续失败触发熔断后，该源停止领取，另一个源的任务全部完成。"""
    good = b"healthy-bytes" * 8
    serve_bytes(server, "/ncar/a.nc", good)
    serve_bytes(server, "/ncar/b-ncar.nc", good)
    server.add("/cds/bad1-cds.nc", _failing_resource())
    server.add("/cds/bad2-cds.nc", _failing_resource())

    ncar_a = make_https_asset(
        server, path="/ncar/a.nc", data=good, source_id="ncar", asset_id="asset-ncar-a"
    )
    ncar_b = make_https_asset(
        server, path="/ncar/b-ncar.nc", data=good, source_id="ncar", asset_id="asset-ncar-b"
    )
    cds_1 = make_https_asset(
        server,
        path="/cds/bad1-cds.nc",
        data=b"y" * 32,
        source_id="cds",
        asset_id="asset-cds-1",
        checksum=False,
    )
    cds_2 = make_https_asset(
        server,
        path="/cds/bad2-cds.nc",
        data=b"z" * 32,
        source_id="cds",
        asset_id="asset-cds-2",
        checksum=False,
    )
    plan = _plan(
        repo,
        plan_id="plan-iso-3",
        request_id="req-iso-3",
        assets=[ncar_a, ncar_b, cds_1, cds_2],
    )
    registry = SourceExecutionRegistry(failure_threshold=1, cooldown_seconds=600)
    runner = _runner(
        config=no_retry_config,
        repo_factory=repo_factory,
        storage=storage,
        integrity=integrity,
        transport=transport,
        registry=registry,
    )
    runner.submit(plan)
    # 单 worker/源：让"熔断后不再领取"成为可确定的断言，而不是靠线程竞争。
    runner.run(plan_id=plan.plan_id, workers_per_source=1)

    states = [repo.load_task(task.task_id).state.value for task in plan.tasks]
    assert states[0] == "COMPLETED"
    assert states[1] == "COMPLETED"
    # CDS 只允许跑一次：熔断后第二个任务保持排队，且状态归因在 CDS 自己身上。
    assert states[2] == "FAILED"
    assert states[3] == "QUEUED"
    assert registry.state("cds").health == "OPEN"
    assert registry.state("ncar").health == "HEALTHY"


def test_metrics_are_per_source(
    no_retry_config: DefaultsConfig,
    repo: SqliteManifestRepository,
    repo_factory: Callable[[], SqliteManifestRepository],
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
    transport: HttpTransportAdapter,
    server: TransferTestServer,
) -> None:
    """吞吐与失败计数按源独立统计。"""
    good = b"metrics-bytes" * 8
    serve_bytes(server, "/ncar/metrics.nc", good)
    serve_bytes(server, "/cds/metrics-cds.nc", b"other" * 8)

    plan = _plan(
        repo,
        plan_id="plan-iso-4",
        request_id="req-iso-4",
        assets=[
            make_https_asset(
                server,
                path="/ncar/metrics.nc",
                data=good,
                source_id="ncar",
                asset_id="asset-metric-ncar",
            ),
            make_https_asset(
                server,
                path="/cds/metrics-cds.nc",
                data=b"other" * 8,
                source_id="cds",
                asset_id="asset-metric-cds",
            ),
        ],
    )
    registry = SourceExecutionRegistry()
    runner = _runner(
        config=no_retry_config,
        repo_factory=repo_factory,
        storage=storage,
        integrity=integrity,
        transport=transport,
        registry=registry,
    )
    runner.submit(plan)
    runner.run(plan_id=plan.plan_id)

    ncar = registry.state("ncar").metrics
    cds = registry.state("cds").metrics
    assert ncar.completed == 1
    assert cds.completed == 1
    assert ncar.bytes_transferred > 0
    assert cds.bytes_transferred > 0
    assert ncar.failed == 0
    assert cds.failed == 0


def _failing_resource() -> object:
    """返回一个恒定 500 的测试资源（确定性失败，不依赖真实外网）。"""
    from tests.unit.test_transfer.http_server import Resource

    return Resource(body=b"server error", status_plan=[500] * 50)


def test_storage_root_is_respected(
    no_retry_config: DefaultsConfig,
    repo: SqliteManifestRepository,
    repo_factory: Callable[[], SqliteManifestRepository],
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
    transport: HttpTransportAdapter,
    server: TransferTestServer,
    tmp_path: Path,
) -> None:
    """文件落到配置的存储根下（不是工作目录）。"""
    payload = b"root-check" * 8
    serve_bytes(server, "/ncar/root.nc", payload)
    plan = _plan(
        repo,
        plan_id="plan-iso-5",
        request_id="req-iso-5",
        assets=[make_https_asset(server, path="/ncar/root.nc", data=payload, source_id="ncar")],
    )
    runner = _runner(
        config=no_retry_config,
        repo_factory=repo_factory,
        storage=storage,
        integrity=integrity,
        transport=transport,
    )
    runner.submit(plan)
    runner.run(plan_id=plan.plan_id)

    records = list(repo.list_file_records(request_id="req-iso-5"))
    assert records, "expected a file record after a successful download"
    assert records[0].local_path.startswith(str(storage.raw_dir))


def test_retry_wait_is_retried_within_the_same_run(
    no_retry_config: DefaultsConfig,
    repo: SqliteManifestRepository,
    repo_factory: Callable[[], SqliteManifestRepository],
    storage: LocalStorageBackend,
    integrity: IntegrityChecker,
    transport: HttpTransportAdapter,
    server: TransferTestServer,
) -> None:
    """一次 500 后进入退避，作业内等到期再跑一轮并成功（不是"失败就结束"）。"""
    from tests.unit.test_transfer.http_server import Resource

    payload = b"flaky-bytes" * 16
    server.add("/ncar/flaky.nc", Resource(body=payload, status_plan=[500]))
    plan = _plan(
        repo,
        plan_id="plan-iso-6",
        request_id="req-iso-6",
        assets=[make_https_asset(server, path="/ncar/flaky.nc", data=payload, source_id="ncar")],
        max_attempts=2,
    )
    runner = _runner(
        config=no_retry_config,
        repo_factory=repo_factory,
        storage=storage,
        integrity=integrity,
        transport=transport,
    )
    runner.submit(plan)
    summary = runner.run(plan_id=plan.plan_id)

    assert repo.load_task(plan.tasks[0].task_id).state.value == "COMPLETED"
    assert summary.unfinished == 0
