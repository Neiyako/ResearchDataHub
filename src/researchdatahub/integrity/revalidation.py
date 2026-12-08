"""下载完成后的**再次验证**与**失败文件重试**。

为什么需要单独的模块
--------------------
首次校验发生在 :class:`~researchdatahub.scheduler.worker.TaskExecutor` 内部
（``RUNNING → VERIFYING → IntegrityChecker``），那是下载生命周期的一部分。
但用户事后仍会遇到两类情况：

1. 文件在磁盘上被外部改动/移动/截断 —— 需要"重新验证"，且**不能覆盖**原始报告；
2. 校验失败或传输失败的文件 —— 需要"重试失败文件"。

两条路径的语义边界
------------------
* **重新验证**只读磁盘、只**追加** ``integrity_reports``（``checker_id="revalidation-v1"``），
  历史报告一条不删（第三轮 §2.5）。
* **重试失败文件**不改写终态任务：终态在状态机里不可离开，因此这里派生**新任务**
  （``<task_id>-r<N>``）并推进到 ``QUEUED``，旧任务与其审计链原样保留。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from researchdatahub.core.errors import RdhError
from researchdatahub.core.integrity_expectations import expected_metadata_for
from researchdatahub.core.models import (
    AcquisitionTask,
    Checksum,
    FileRecord,
    IntegrityCheckKind,
    IntegrityReport,
    IntegrityStatus,
    JsonValue,
)
from researchdatahub.core.ports import ManifestRepository
from researchdatahub.core.state import TaskState, transition

__all__ = [
    "PathIntegrityChecker",
    "RevalidationResult",
    "requeue_failed_tasks",
    "revalidate_request",
]


class PathIntegrityChecker(Protocol):
    """``IntegrityChecker.check_path`` 所需的最小能力（便于测试注入假实现）。"""

    def check_path(
        self,
        path: Path,
        *,
        kinds: Sequence[str] | None = None,
        expected_size: int | None = None,
        expected_checksum: Checksum | None = None,
        expected_metadata: Mapping[str, object] | None = None,
    ) -> Any:
        """对任意路径做完整性体检。"""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _new_report_id() -> str:
    return f"reval-{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True)
class RevalidatedFile:
    """单个文件的再次验证结论。"""

    file_id: str
    task_id: str
    path: str
    status: str
    size_bytes: int
    failures: tuple[str, ...]
    report_id: str
    missing: bool = False

    def as_dict(self) -> dict[str, object]:
        """JSON 友好视图。"""
        return {
            "file_id": self.file_id,
            "task_id": self.task_id,
            "path": self.path,
            "status": self.status,
            "size_bytes": self.size_bytes,
            "failures": list(self.failures),
            "report_id": self.report_id,
            "missing": self.missing,
        }


@dataclass(frozen=True)
class RevalidationResult:
    """一次重新验证的汇总。"""

    request_ids: tuple[str, ...]
    files: tuple[RevalidatedFile, ...]

    @property
    def passed(self) -> int:
        """通过数。"""
        return sum(1 for item in self.files if item.status == IntegrityStatus.PASSED.value)

    @property
    def failed(self) -> int:
        """失败数（含文件已不存在）。"""
        return sum(1 for item in self.files if item.status == IntegrityStatus.FAILED.value)

    @property
    def unknown(self) -> int:
        """无法判定数（``UNKNOWN`` / ``SKIPPED`` 都不等于通过）。"""
        return sum(
            1
            for item in self.files
            if item.status in (IntegrityStatus.UNKNOWN.value, IntegrityStatus.SKIPPED.value)
        )

    def as_dict(self) -> dict[str, object]:
        """JSON 友好视图（含一句人话结论）。"""
        if not self.files:
            conclusion = "没有可验证的文件记录。"
        elif self.failed:
            conclusion = f"{len(self.files)} 个文件中 {self.failed} 个未通过完整性验证。"
        elif self.unknown:
            conclusion = (
                f"{len(self.files) - self.unknown} 个文件通过验证，"
                f"{self.unknown} 个缺少足够证据无法判定。"
            )
        else:
            conclusion = f"全部 {len(self.files)} 个文件通过完整性验证。"
        return {
            "request_ids": list(self.request_ids),
            "total": len(self.files),
            "passed": self.passed,
            "failed": self.failed,
            "unknown": self.unknown,
            "conclusion": conclusion,
            "files": [item.as_dict() for item in self.files],
        }


def _expected_metadata(repo: ManifestRepository, request_id: str) -> Mapping[str, object] | None:
    """从已登记的需求契约里取科学期望值（与首次校验同一来源，不用远端自述）。"""
    try:
        request = repo.get_request(request_id)
    except RdhError:
        return None
    metadata = request.metadata
    expected: dict[str, object] = {
        "variables": [spec.name for spec in metadata.variables],
        "temporal_coverage": {
            "start": metadata.temporal_coverage.start.isoformat(),
            "end": metadata.temporal_coverage.end.isoformat(),
        },
    }
    native = metadata.extensions.get("rdh.provider_native")
    if isinstance(native, Mapping):
        aliases: dict[str, list[str]] = {}
        for semantic, mapping in native.items():
            if isinstance(mapping, Mapping):
                values = [str(value) for value in mapping.values() if str(value)]
                if values:
                    aliases[str(semantic)] = values
        if aliases:
            expected["native_names"] = aliases
    return expected


def _checks_for(repo: ManifestRepository, request_id: str) -> tuple[str, ...]:
    try:
        request = repo.get_request(request_id)
    except RdhError:
        return (
            IntegrityCheckKind.SIZE_MATCH.value,
            IntegrityCheckKind.CHECKSUM_MATCH.value,
            IntegrityCheckKind.NETCDF_OPENABLE.value,
        )
    return tuple(kind.value for kind in request.checks) or (
        IntegrityCheckKind.SIZE_MATCH.value,
        IntegrityCheckKind.CHECKSUM_MATCH.value,
    )


def _report_from_check(
    *,
    record: FileRecord,
    status: IntegrityStatus,
    checks: Sequence[str],
    failures: Sequence[str],
    observed: Mapping[str, object],
    checker_id: str,
    now: datetime,
) -> IntegrityReport:
    kinds: list[IntegrityCheckKind] = []
    for value in checks:
        try:
            kinds.append(IntegrityCheckKind(value))
        except ValueError:
            continue
    return IntegrityReport(
        report_id=_new_report_id(),
        task_id=record.task_id,
        file_id=record.file_id,
        status=status,
        checks=kinds,
        failures=list(failures),
        expected={"size_bytes": record.size_bytes, "checksum": record.checksum.value},
        observed=_json_map(observed),
        checked_at=now,
        checker_id=checker_id,
    )


def revalidate_request(
    repo: ManifestRepository,
    checker: PathIntegrityChecker,
    *,
    request_ids: Sequence[str],
    checker_id: str = "revalidation-v1",
    clock: Callable[[], datetime] | None = None,
) -> RevalidationResult:
    """对给定请求下的全部文件重新跑完整性链，并追加新报告。

    文件已不存在时**不抛异常**：记一条 ``FAILED`` 报告（``missing`` = True），
    让"文件被删了"成为可见事实，而不是静默跳过。
    """
    now_fn = clock or _utc_now
    results: list[RevalidatedFile] = []
    seen: set[str] = set()
    for request_id in request_ids:
        if request_id in seen:
            continue
        seen.add(request_id)
        checks = _checks_for(repo, request_id)
        fallback_metadata = _expected_metadata(repo, request_id)
        for record in repo.list_file_records(request_id=request_id):
            now = now_fn()
            try:
                task = repo.load_task(record.task_id)
            except RdhError:
                task = None
            # 资产级期望值优先：单变量 NCSS 文件不能拿整个请求的变量集合去比对。
            expected_metadata = (
                expected_metadata_for(repo, task) if task is not None else fallback_metadata
            )
            path = Path(record.local_path)
            if not path.is_file():
                report = _report_from_check(
                    record=record,
                    status=IntegrityStatus.FAILED,
                    checks=checks,
                    failures=["exists: 文件已不在原路径"],
                    observed={"path": str(path), "exists": False},
                    checker_id=checker_id,
                    now=now,
                )
                repo.save_integrity_report(report)
                results.append(
                    RevalidatedFile(
                        file_id=record.file_id,
                        task_id=record.task_id,
                        path=str(path),
                        status=IntegrityStatus.FAILED.value,
                        size_bytes=record.size_bytes,
                        failures=("exists: 文件已不在原路径",),
                        report_id=report.report_id,
                        missing=True,
                    )
                )
                continue
            outcome = checker.check_path(
                path,
                kinds=list(checks),
                expected_size=record.size_bytes,
                expected_checksum=Checksum(value=record.checksum.value),
                expected_metadata=expected_metadata,
            )
            status = _map_status(outcome.status)
            checks_run = [result.kind.value for result in outcome.checks if result.kind.value]
            report = _report_from_check(
                record=record,
                status=status,
                checks=checks_run or checks,
                failures=list(outcome.failures),
                observed={
                    "path": str(outcome.path),
                    "size_bytes": outcome.size_bytes,
                    "sha256": outcome.sha256,
                    "actual_format": outcome.actual_format,
                },
                checker_id=checker_id,
                now=now,
            )
            repo.save_integrity_report(report)
            results.append(
                RevalidatedFile(
                    file_id=record.file_id,
                    task_id=record.task_id,
                    path=str(outcome.path),
                    status=status.value,
                    size_bytes=outcome.size_bytes,
                    failures=tuple(outcome.failures),
                    report_id=report.report_id,
                )
            )
    return RevalidationResult(request_ids=tuple(dict.fromkeys(request_ids)), files=tuple(results))


def _json_map(mapping: Mapping[str, object]) -> dict[str, JsonValue]:
    """把 ``Mapping[str, object]`` 收窄成契约允许的 JSON 字典（不可序列化值转字符串）。"""
    result: dict[str, JsonValue] = {}
    for key, value in mapping.items():
        if value is None or isinstance(value, (str, int, float, bool)):
            result[str(key)] = value
        else:
            result[str(key)] = str(value)
    return result


def _map_status(value: Any) -> IntegrityStatus:
    """把 ``CheckStatus`` / ``PathCheckResult.status`` 映射成契约状态。

    未知取值一律 ``UNKNOWN``：宁可说"无法判定"，也不把看不懂的结论当通过。
    """
    text = str(getattr(value, "value", value))
    if text == "passed":
        return IntegrityStatus.PASSED
    if text == "failed":
        return IntegrityStatus.FAILED
    if text == "skipped":
        return IntegrityStatus.SKIPPED
    return IntegrityStatus.UNKNOWN


def requeue_failed_tasks(
    repo: ManifestRepository,
    *,
    task_ids: Sequence[str],
    reason: str = "用户重试失败文件",
    clock: Callable[[], datetime] | None = None,
) -> list[str]:
    """为失败/隔离任务派生新任务并推进到 ``QUEUED``，返回新任务 ID。

    不改写原终态任务：终态在状态机里不可离开（ADR-0004），重试必然是**新的一次尝试**。
    新任务沿用原 ``plan_id`` / ``request_id`` / 资产，因此仍会被同一个作业范围扫到。
    """
    now_fn = clock or _utc_now
    created: list[str] = []
    for task_id in dict.fromkeys(task_ids):
        try:
            original = repo.load_task(task_id)
        except RdhError:
            continue
        if original.state not in (TaskState.FAILED, TaskState.QUARANTINED):
            continue
        new_id = _derived_task_id(repo, original.task_id)
        now = now_fn()
        task = AcquisitionTask(
            task_id=new_id,
            plan_id=original.plan_id,
            request_id=original.request_id,
            asset=original.asset,
            state=TaskState.PLANNED,
            priority=original.priority,
            attempt=0,
            max_attempts=original.max_attempts,
            notes=[f"retry of {original.task_id}: {reason}"],
        )
        repo.save_task(task)
        queued = transition(task, TaskState.QUEUED, reason=f"requeue for retry: {reason}", now=now)
        repo.save_task_and_event(
            queued,
            expected_state=TaskState.PLANNED,
            event="task_requeued",
            payload={"source_task": original.task_id, "reason": reason},
        )
        created.append(new_id)
    return created


def _derived_task_id(repo: ManifestRepository, task_id: str) -> str:
    """生成一个从未用过的新任务 ID（``<orig>-r<N>``，长度受 Identifier 限制）。"""
    for index in range(1, 50):
        suffix = f"-r{index}"
        candidate = f"{task_id[: 63 - len(suffix)]}{suffix}"
        try:
            repo.load_task(candidate)
        except RdhError:
            return candidate
    raise RdhError("cannot derive a retry task id", detail={"task_id": task_id, "tried": 49})
