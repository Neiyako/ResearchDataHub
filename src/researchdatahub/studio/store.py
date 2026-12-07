"""计划工作室的 SQLite 持久化。

边界
----
* 只存**事实**：计划内容、版本快照、校验报告、预分配目标、作业状态、测速记录。
* 业务判断（能否确认、能否执行）在 :mod:`researchdatahub.studio.service`，
  本模块不做状态机推理。
* 与 ``manifest`` 共用连接工厂（同一 WAL 库），但**不复用**其 repository：两类实体
  生命周期不同，混在一起会让 144 组任务状态测试失去边界。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from researchdatahub.core.errors import ManifestError
from researchdatahub.core.models import JsonValue
from researchdatahub.manifest.connection import ManifestConnectionFactory
from researchdatahub.studio.errors import PlanStateError
from researchdatahub.studio.models import (
    DownloadPlan,
    PlanStatus,
    PlanValidationReport,
    PlanVersion,
    StorageTarget,
)

__all__ = [
    "BenchmarkRecord",
    "ConversationRecord",
    "JobRecord",
    "PlanSummary",
    "StudioStore",
]

_JOB_STATES = frozenset({"PENDING", "RUNNING", "PAUSED", "COMPLETED", "FAILED", "CANCELLED"})


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


@dataclass(frozen=True)
class PlanSummary:
    """计划列表项（不携带完整内容）。"""

    plan_id: str
    title: str
    dataset_id: str
    status: PlanStatus
    current_version: int
    updated_at: datetime


@dataclass(frozen=True)
class JobRecord:
    """一次"确认的计划"的执行作业。"""

    job_id: str
    plan_id: str
    plan_version: int
    acquisition_plan_id: str | None
    state: str
    error: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ConversationRecord:
    """多轮规划对话（含草稿）。"""

    conversation_id: str
    title: str
    provider_id: str | None
    model: str | None
    messages: tuple[Mapping[str, object], ...]
    draft: Mapping[str, object] | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class BenchmarkRecord:
    """一次真实网络测速。``status`` 为 OK / FAILED / CANCELLED。"""

    record_id: int
    target: str
    method: str
    status: str
    route_id: str | None
    source_id: str | None
    dns_ms: float | None
    tcp_ms: float | None
    tls_ms: float | None
    ttfb_ms: float | None
    duration_ms: float | None
    bytes_read: int
    throughput_bps: float | None
    error: str | None
    created_at: datetime


class StudioStore:
    """计划工作室的持久化入口（线程安全：每次调用独立连接，写走单事务）。"""

    def __init__(self, factory: ManifestConnectionFactory, *, clock: Any = None) -> None:
        self._factory = factory
        self._clock = clock or _utc_now

    # -- 计划 ------------------------------------------------------------ #
    def save_plan(self, plan: DownloadPlan) -> None:
        """写入或更新计划当前版本（版本快照另走 :meth:`save_version`）。"""
        payload = plan.model_dump_json()

        def operation(connection: sqlite3.Connection) -> None:
            cursor = connection.execute(
                """
                INSERT INTO studio_plans
                    (plan_id, title, dataset_id, status, current_version, digest,
                     plan_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plan_id) DO UPDATE SET
                    title = excluded.title,
                    dataset_id = excluded.dataset_id,
                    status = excluded.status,
                    current_version = excluded.current_version,
                    digest = excluded.digest,
                    plan_json = excluded.plan_json,
                    updated_at = excluded.updated_at
                WHERE studio_plans.status != 'CONFIRMED'
                """,
                (
                    plan.plan_id,
                    plan.title,
                    plan.dataset_id,
                    plan.status.value,
                    plan.version,
                    plan.fingerprint(),
                    payload,
                    _stamp(plan.created_at),
                    _stamp(plan.updated_at),
                ),
            )
            if cursor.rowcount == 0:
                raise ManifestError(
                    f"plan {plan.plan_id!r} is CONFIRMED; edits must create a new plan"
                )

        self._factory.run_write(operation)

    def save_plan_with_version(
        self,
        plan: DownloadPlan,
        version: PlanVersion,
        *,
        expected_version: int | None = None,
    ) -> None:
        """在**同一事务**内写入计划当前版本与不可变快照。

        分开写会在两步之间崩溃时留下"版本号已前进但快照缺失"的不一致状态。
        ``expected_version`` 提供乐观并发：调用方基于哪一版读取，就必须从哪一版写入。
        """
        guard = "studio_plans.status != 'CONFIRMED'"
        guard_params: tuple[object, ...] = ()
        if expected_version is not None:
            guard += " AND studio_plans.current_version = ?"
            guard_params = (expected_version,)

        def operation(connection: sqlite3.Connection) -> None:
            try:
                cursor = connection.execute(
                    f"""
                    INSERT INTO studio_plans
                        (plan_id, title, dataset_id, status, current_version, digest,
                         plan_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(plan_id) DO UPDATE SET
                        title = excluded.title,
                        dataset_id = excluded.dataset_id,
                        status = excluded.status,
                        current_version = excluded.current_version,
                        digest = excluded.digest,
                        plan_json = excluded.plan_json,
                        updated_at = excluded.updated_at
                    WHERE {guard}
                    """,
                    (
                        plan.plan_id,
                        plan.title,
                        plan.dataset_id,
                        plan.status.value,
                        plan.version,
                        plan.fingerprint(),
                        plan.model_dump_json(),
                        _stamp(plan.created_at),
                        _stamp(plan.updated_at),
                        *guard_params,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PlanStateError(
                    f"plan {plan.plan_id!r} changed while saving; reload and retry",
                    detail={"plan_id": plan.plan_id, "expected_version": expected_version},
                ) from exc
            if cursor.rowcount == 0:
                raise PlanStateError(
                    f"plan {plan.plan_id!r} is CONFIRMED or changed concurrently; reload and retry",
                    detail={"plan_id": plan.plan_id, "expected_version": expected_version},
                )
            try:
                connection.execute(
                    """
                    INSERT INTO studio_plan_versions
                        (version_id, plan_id, version, status, digest, snapshot,
                         created_at, confirmed_at, confirmed_by, note)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        version.version_id,
                        version.plan_id,
                        version.version,
                        version.status.value,
                        version.digest,
                        json.dumps(dict(version.snapshot), ensure_ascii=False),
                        _stamp(version.created_at),
                        _stamp(version.confirmed_at) if version.confirmed_at else None,
                        version.confirmed_by,
                        version.note,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PlanStateError(
                    f"plan {plan.plan_id!r} version {version.version} already exists; "
                    "reload and retry",
                    detail={"plan_id": plan.plan_id, "version": version.version},
                ) from exc

        self._factory.run_write(operation)

    def get_plan(self, plan_id: str) -> DownloadPlan:
        """读取计划当前版本。"""
        with contextlib.closing(self._factory.connect()) as connection:
            row = connection.execute(
                "SELECT plan_json FROM studio_plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
        if row is None:
            from researchdatahub.studio.errors import PlanNotFoundError

            raise PlanNotFoundError(f"plan {plan_id!r} not found")
        return DownloadPlan.model_validate_json(row[0])

    def list_plans(self, *, limit: int = 50, status: PlanStatus | None = None) -> list[PlanSummary]:
        """按更新时间倒序列出计划。"""
        query = (
            "SELECT plan_id, title, dataset_id, status, current_version, updated_at "
            "FROM studio_plans"
        )
        params: list[object] = []
        if status is not None:
            query += " WHERE status = ?"
            params.append(status.value)
        query += " ORDER BY updated_at DESC, plan_id DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))
        with contextlib.closing(self._factory.connect()) as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            PlanSummary(
                plan_id=str(row[0]),
                title=str(row[1]),
                dataset_id=str(row[2]),
                status=PlanStatus(str(row[3])),
                current_version=int(row[4]),
                updated_at=_parse(str(row[5])),
            )
            for row in rows
        ]

    # -- 版本快照 -------------------------------------------------------- #
    def next_version(self, plan_id: str) -> int:
        """下一个版本号（不存在计划时从 1 开始）。"""
        with contextlib.closing(self._factory.connect()) as connection:
            row = connection.execute(
                "SELECT MAX(version) FROM studio_plan_versions WHERE plan_id = ?", (plan_id,)
            ).fetchone()
        raw = row[0] if row else None
        return 1 if raw is None else int(raw) + 1

    def save_version(self, version: PlanVersion) -> None:
        """写入不可变版本快照。同一 ``(plan_id, version)`` 重复写入直接失败。"""

        def operation(connection: sqlite3.Connection) -> None:
            connection.execute(
                """
                INSERT INTO studio_plan_versions
                    (version_id, plan_id, version, status, digest, snapshot,
                     created_at, confirmed_at, confirmed_by, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version.version_id,
                    version.plan_id,
                    version.version,
                    version.status.value,
                    version.digest,
                    json.dumps(dict(version.snapshot), ensure_ascii=False),
                    _stamp(version.created_at),
                    _stamp(version.confirmed_at) if version.confirmed_at else None,
                    version.confirmed_by,
                    version.note,
                ),
            )

        try:
            self._factory.run_write(operation)
        except ManifestError as exc:
            raise ManifestError(
                f"cannot save plan version {version.plan_id!r} v{version.version}",
                detail={"reason": str(exc)},
            ) from exc

    def list_versions(self, plan_id: str) -> list[PlanVersion]:
        """按版本号升序返回全部快照。"""
        with contextlib.closing(self._factory.connect()) as connection:
            rows = connection.execute(
                """
                SELECT version_id, plan_id, version, status, digest, snapshot,
                       created_at, confirmed_at, confirmed_by, note
                FROM studio_plan_versions WHERE plan_id = ? ORDER BY version ASC
                """,
                (plan_id,),
            ).fetchall()
        return [self._version_from_row(row) for row in rows]

    def get_version(self, plan_id: str, version: int) -> PlanVersion:
        """读取单个版本快照。"""
        with contextlib.closing(self._factory.connect()) as connection:
            row = connection.execute(
                """
                SELECT version_id, plan_id, version, status, digest, snapshot,
                       created_at, confirmed_at, confirmed_by, note
                FROM studio_plan_versions WHERE plan_id = ? AND version = ?
                """,
                (plan_id, version),
            ).fetchone()
        if row is None:
            from researchdatahub.studio.errors import PlanNotFoundError

            raise PlanNotFoundError(f"plan {plan_id!r} version {version} not found")
        return self._version_from_row(row)

    @staticmethod
    def _version_from_row(row: sqlite3.Row | tuple[Any, ...]) -> PlanVersion:
        return PlanVersion(
            version_id=str(row[0]),
            plan_id=str(row[1]),
            version=int(row[2]),
            status=PlanStatus(str(row[3])),
            digest=str(row[4]),
            snapshot=cast(dict[str, JsonValue], json.loads(str(row[5]))),
            created_at=_parse(str(row[6])),
            confirmed_at=_parse(str(row[7])) if row[7] else None,
            confirmed_by=cast(str | None, row[8]),
            note=cast(str | None, row[9]),
        )

    # -- 校验报告 -------------------------------------------------------- #
    def save_validation(self, report: PlanValidationReport, *, stage: str) -> None:
        """归档一次校验报告（确认流程必须能在事后证明校验发生过）。"""

        def operation(connection: sqlite3.Connection) -> None:
            connection.execute(
                """
                INSERT INTO studio_plan_validations
                    (plan_id, plan_digest, stage, passed, report_json, validated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    report.plan_id,
                    report.plan_digest,
                    stage,
                    1 if report.passed else 0,
                    report.model_dump_json(),
                    _stamp(report.validated_at),
                ),
            )

        self._factory.run_write(operation)

    def list_validations(self, plan_id: str, *, limit: int = 20) -> list[PlanValidationReport]:
        """按时间倒序返回校验历史。"""
        with contextlib.closing(self._factory.connect()) as connection:
            rows = connection.execute(
                """
                SELECT report_json FROM studio_plan_validations
                WHERE plan_id = ? ORDER BY validated_at DESC, validation_id DESC LIMIT ?
                """,
                (plan_id, max(1, min(limit, 200))),
            ).fetchall()
        return [PlanValidationReport.model_validate_json(str(row[0])) for row in rows]

    # -- 预分配存储目标 -------------------------------------------------- #
    def save_targets(self, plan_id: str, version: int, targets: Sequence[StorageTarget]) -> None:
        """替换该版本的预分配目标列表。"""

        def operation(connection: sqlite3.Connection) -> None:
            connection.execute(
                "DELETE FROM studio_storage_targets WHERE plan_id = ? AND version = ?",
                (plan_id, version),
            )
            now = _stamp(self._clock())
            connection.executemany(
                """
                INSERT INTO studio_storage_targets
                    (plan_id, version, target_id, request_key, relative_dir,
                     file_name, expected_bytes, state, final_path, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'PLANNED', NULL, ?)
                """,
                [
                    (
                        plan_id,
                        version,
                        target.target_id,
                        target.request_key,
                        target.relative_dir,
                        target.file_name,
                        target.expected_bytes,
                        now,
                    )
                    for target in targets
                ],
            )

        self._factory.run_write(operation)

    def list_targets(self, plan_id: str, version: int) -> list[Mapping[str, object]]:
        """返回目标的落库视图（含 state/final_path）。"""
        with contextlib.closing(self._factory.connect()) as connection:
            rows = connection.execute(
                """
                SELECT target_id, request_key, relative_dir, file_name, expected_bytes,
                       state, final_path
                FROM studio_storage_targets
                WHERE plan_id = ? AND version = ? ORDER BY target_id ASC
                """,
                (plan_id, version),
            ).fetchall()
        return [
            {
                "target_id": str(row[0]),
                "request_key": str(row[1]),
                "relative_dir": str(row[2]),
                "file_name": str(row[3]),
                "expected_bytes": int(row[4]),
                "state": str(row[5]),
                "final_path": cast(str | None, row[6]),
            }
            for row in rows
        ]

    # -- 作业 ------------------------------------------------------------ #
    def create_job(
        self,
        *,
        job_id: str,
        plan_id: str,
        plan_version: int,
        acquisition_plan_id: str | None = None,
        state: str = "PENDING",
    ) -> JobRecord:
        """创建作业记录。"""
        if state not in _JOB_STATES:
            raise ManifestError(f"invalid job state {state!r}")
        now = self._clock()

        def operation(connection: sqlite3.Connection) -> None:
            connection.execute(
                """
                INSERT INTO studio_jobs
                    (job_id, plan_id, plan_version, acquisition_plan_id, state,
                     error, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    job_id,
                    plan_id,
                    plan_version,
                    acquisition_plan_id,
                    state,
                    _stamp(now),
                    _stamp(now),
                ),
            )

        self._factory.run_write(operation)
        return JobRecord(
            job_id=job_id,
            plan_id=plan_id,
            plan_version=plan_version,
            acquisition_plan_id=acquisition_plan_id,
            state=state,
            error=None,
            created_at=now,
            updated_at=now,
        )

    def update_job(
        self,
        job_id: str,
        *,
        state: str | None = None,
        acquisition_plan_id: str | None = None,
        error: str | None = None,
    ) -> None:
        """更新作业状态（不做状态机推理，由 service 决定合法转移）。"""
        if state is not None and state not in _JOB_STATES:
            raise ManifestError(f"invalid job state {state!r}")
        assignments: list[str] = ["updated_at = ?"]
        params: list[object] = [_stamp(self._clock())]
        if state is not None:
            assignments.append("state = ?")
            params.append(state)
        if acquisition_plan_id is not None:
            assignments.append("acquisition_plan_id = ?")
            params.append(acquisition_plan_id)
        if error is not None:
            assignments.append("error = ?")
            params.append(error[:2048])
        params.append(job_id)

        def operation(connection: sqlite3.Connection) -> None:
            cursor = connection.execute(
                f"UPDATE studio_jobs SET {', '.join(assignments)} WHERE job_id = ?", params
            )
            if cursor.rowcount == 0:
                raise ManifestError(f"job {job_id!r} not found")

        self._factory.run_write(operation)

    def get_job(self, job_id: str) -> JobRecord:
        """读取作业。"""
        with contextlib.closing(self._factory.connect()) as connection:
            row = connection.execute(
                """
                SELECT job_id, plan_id, plan_version, acquisition_plan_id, state,
                       error, created_at, updated_at
                FROM studio_jobs WHERE job_id = ?
                """,
                (job_id,),
            ).fetchone()
        if row is None:
            raise ManifestError(f"job {job_id!r} not found")
        return self._job_from_row(row)

    def list_jobs(self, *, limit: int = 100) -> list[JobRecord]:
        """按创建时间倒序列出作业。"""
        with contextlib.closing(self._factory.connect()) as connection:
            rows = connection.execute(
                """
                SELECT job_id, plan_id, plan_version, acquisition_plan_id, state,
                       error, created_at, updated_at
                FROM studio_jobs ORDER BY created_at DESC, job_id DESC LIMIT ?
                """,
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [self._job_from_row(row) for row in rows]

    @staticmethod
    def _job_from_row(row: sqlite3.Row | tuple[Any, ...]) -> JobRecord:
        return JobRecord(
            job_id=str(row[0]),
            plan_id=str(row[1]),
            plan_version=int(row[2]),
            acquisition_plan_id=cast(str | None, row[3]),
            state=str(row[4]),
            error=cast(str | None, row[5]),
            created_at=_parse(str(row[6])),
            updated_at=_parse(str(row[7])),
        )

    # -- 对话 ------------------------------------------------------------ #
    def save_conversation(
        self,
        *,
        conversation_id: str,
        title: str,
        messages: Sequence[Mapping[str, object]],
        provider_id: str | None = None,
        model: str | None = None,
        draft: Mapping[str, object] | None = None,
    ) -> None:
        """写入或更新对话。"""
        now = self._clock()

        def operation(connection: sqlite3.Connection) -> None:
            connection.execute(
                """
                INSERT INTO studio_conversations
                    (conversation_id, provider_id, model, title, messages_json,
                     draft_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(conversation_id) DO UPDATE SET
                    provider_id = excluded.provider_id,
                    model = excluded.model,
                    title = excluded.title,
                    messages_json = excluded.messages_json,
                    draft_json = excluded.draft_json,
                    updated_at = excluded.updated_at
                """,
                (
                    conversation_id,
                    provider_id,
                    model,
                    title,
                    json.dumps(list(messages), ensure_ascii=False),
                    json.dumps(draft, ensure_ascii=False) if draft is not None else None,
                    _stamp(now),
                    _stamp(now),
                ),
            )

        self._factory.run_write(operation)

    def get_conversation(self, conversation_id: str) -> ConversationRecord:
        """读取对话。"""
        with contextlib.closing(self._factory.connect()) as connection:
            row = connection.execute(
                """
                SELECT conversation_id, title, provider_id, model, messages_json,
                       draft_json, created_at, updated_at
                FROM studio_conversations WHERE conversation_id = ?
                """,
                (conversation_id,),
            ).fetchone()
        if row is None:
            from researchdatahub.studio.errors import PlanNotFoundError

            raise PlanNotFoundError(f"conversation {conversation_id!r} not found")
        return ConversationRecord(
            conversation_id=str(row[0]),
            title=str(row[1]),
            provider_id=cast(str | None, row[2]),
            model=cast(str | None, row[3]),
            messages=tuple(cast(list[Mapping[str, object]], json.loads(str(row[4])))),
            draft=cast(
                Mapping[str, object] | None,
                json.loads(str(row[5])) if row[5] else None,
            ),
            created_at=_parse(str(row[6])),
            updated_at=_parse(str(row[7])),
        )

    def list_conversations(self, *, limit: int = 50) -> list[ConversationRecord]:
        """按更新时间倒序列出对话。"""
        with contextlib.closing(self._factory.connect()) as connection:
            rows = connection.execute(
                "SELECT conversation_id FROM studio_conversations ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [self.get_conversation(str(row[0])) for row in rows]

    # -- 测速 ------------------------------------------------------------ #
    def save_benchmark(self, record: BenchmarkRecord) -> int:
        """写入测速记录并返回自增 ID。"""

        def operation(connection: sqlite3.Connection) -> int:
            cursor = connection.execute(
                """
                INSERT INTO benchmark_records
                    (target, route_id, source_id, method, status, dns_ms, tcp_ms, tls_ms,
                     ttfb_ms, duration_ms, bytes_read, throughput_bps, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.target,
                    record.route_id,
                    record.source_id,
                    record.method,
                    record.status,
                    record.dns_ms,
                    record.tcp_ms,
                    record.tls_ms,
                    record.ttfb_ms,
                    record.duration_ms,
                    record.bytes_read,
                    record.throughput_bps,
                    record.error,
                    _stamp(record.created_at),
                ),
            )
            return int(cursor.lastrowid or 0)

        return self._factory.run_write(operation)

    def list_benchmarks(self, *, limit: int = 100) -> list[BenchmarkRecord]:
        """按时间倒序返回测速历史。"""
        with contextlib.closing(self._factory.connect()) as connection:
            rows = connection.execute(
                """
                SELECT record_id, target, method, status, route_id, source_id,
                       dns_ms, tcp_ms, tls_ms, ttfb_ms, duration_ms, bytes_read,
                       throughput_bps, error, created_at
                FROM benchmark_records ORDER BY created_at DESC, record_id DESC LIMIT ?
                """,
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [
            BenchmarkRecord(
                record_id=int(row[0]),
                target=str(row[1]),
                method=str(row[2]),
                status=str(row[3]),
                route_id=cast(str | None, row[4]),
                source_id=cast(str | None, row[5]),
                dns_ms=cast(float | None, row[6]),
                tcp_ms=cast(float | None, row[7]),
                tls_ms=cast(float | None, row[8]),
                ttfb_ms=cast(float | None, row[9]),
                duration_ms=cast(float | None, row[10]),
                bytes_read=int(row[11]),
                throughput_bps=cast(float | None, row[12]),
                error=cast(str | None, row[13]),
                created_at=_parse(str(row[14])),
            )
            for row in rows
        ]
