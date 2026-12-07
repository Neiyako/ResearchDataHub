"""计划工作室的业务编排：创建 → 校验 → 版本化 → 人工确认 → 生成作业。

状态规则（写死在代码里，不靠调用方自觉）
----------------------------------------
* **只有 VALIDATED 的校验报告通过后**才能确认；确认会再跑一次 ``confirm`` 阶段校验。
* 每次保存/确认都会产生**新版本号 + 不可变快照**，旧版本只读。
* 确认后的计划内容冻结；要改就基于它派生新草稿（``parent_version`` 指回旧版本）。
* 本模块**不启动下载**；执行由 :mod:`researchdatahub.scheduler` 与 API 层负责。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from researchdatahub.policy import PolicyEngine, evaluate_download_plan
from researchdatahub.studio.errors import PlanNotConfirmableError, PlanStateError
from researchdatahub.studio.models import (
    DownloadPlan,
    PlanStatus,
    PlanValidationReport,
    PlanVersion,
    StorageTarget,
)
from researchdatahub.studio.store import JobRecord, PlanSummary, StudioStore
from researchdatahub.studio.validator import (
    CapabilityLookup,
    PlanStage,
    StorageProbe,
    assert_confirmable,
    default_storage_probe,
    plan_digest,
    validate_plan,
)

__all__ = ["PlanStudioService"]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


class PlanStudioService:
    """面向 API / CLI / MCP 的统一计划服务。

    Parameters
    ----------
    store:
        SQLite 持久化。
    storage_probe:
        存储探测；默认真实文件系统。测试注入假探针，避免碰用户磁盘。
    capability_lookup:
        ``route_id -> 证据``；由路由层装配。缺省时校验器只依赖计划内自带的状态字段。
    clock:
        可注入时钟。
    """

    def __init__(
        self,
        store: StudioStore,
        *,
        storage_probe: StorageProbe | None = default_storage_probe,
        capability_lookup: CapabilityLookup | None = None,
        policy_engine: PolicyEngine | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._storage_probe = storage_probe
        self._capability_lookup = capability_lookup
        self._policy_engine = policy_engine
        self._clock = clock or _utc_now

    # -- 查询 ------------------------------------------------------------ #
    def get(self, plan_id: str) -> DownloadPlan:
        """读取计划当前版本。"""
        return self._store.get_plan(plan_id)

    def list_plans(self, *, limit: int = 50, status: PlanStatus | None = None) -> list[PlanSummary]:
        """列出计划摘要。"""
        return self._store.list_plans(limit=limit, status=status)

    def versions(self, plan_id: str) -> list[PlanVersion]:
        """列出全部不可变版本快照。"""
        return self._store.list_versions(plan_id)

    def validations(self, plan_id: str, *, limit: int = 20) -> list[PlanValidationReport]:
        """列出校验历史。"""
        return self._store.list_validations(plan_id, limit=limit)

    # -- 编辑 ------------------------------------------------------------ #
    def save_draft(self, plan: DownloadPlan) -> DownloadPlan:
        """保存草稿并产生新版本快照。

        已确认的计划不允许原地编辑（会破坏"确认过什么就执行什么"的审计链）；
        调用方应基于它复制出新的 ``plan_id``，或显式 ``reopen``。
        """
        from researchdatahub.studio.errors import PlanNotFoundError

        try:
            existing = self._store.get_plan(plan.plan_id)
        except PlanNotFoundError:
            existing = None
        if existing is not None and existing.status is PlanStatus.CONFIRMED:
            raise PlanStateError(
                f"plan {plan.plan_id!r} is CONFIRMED and cannot be edited; derive a new plan"
            )

        next_version = self._store.next_version(plan.plan_id)
        now = self._clock()
        draft = plan.model_copy(
            update={
                "version": next_version,
                "parent_version": existing.version if existing is not None else None,
                "status": PlanStatus.DRAFT,
                "created_at": existing.created_at if existing is not None else now,
                "updated_at": now,
            }
        )
        self._store.save_plan_with_version(
            draft,
            self._snapshot(draft, status=PlanStatus.DRAFT, note="draft"),
            expected_version=existing.version if existing is not None else 0,
        )
        if existing is None:
            self._supersede_siblings(draft)
        return draft

    def save_targets(self, plan: DownloadPlan) -> None:
        """把计划里的预分配目标写入独立表（便于按请求更新状态）。"""
        self._store.save_targets(plan.plan_id, plan.version, plan.storage.targets)

    # -- 校验 ------------------------------------------------------------ #
    def validate(self, plan_id: str, *, stage: PlanStage = "draft") -> PlanValidationReport:
        """对当前版本执行校验并归档报告。"""
        plan = self._store.get_plan(plan_id)
        report = validate_plan(
            plan,
            stage=stage,
            storage_probe=self._storage_probe,
            capability_lookup=self._capability_lookup,
            policy_engine=self._policy_engine,
            clock=self._clock,
        )
        self._store.save_validation(report, stage=stage)
        return report

    # -- 确认 ------------------------------------------------------------ #
    def confirm(
        self,
        plan_id: str,
        *,
        confirmed_by: str,
        note: str | None = None,
    ) -> DownloadPlan:
        """人工确认计划：再次校验 → 生成新版本（CONFIRMED）→ 固化存储目标。

        Raises
        ------
        PlanNotConfirmableError
            校验未通过（包含未资格验证的路线、存储不可用、空间不足等）。
        PlanStateError
            计划已确认或已拒绝。
        """
        plan = self._store.get_plan(plan_id)
        if plan.status is PlanStatus.CONFIRMED:
            raise PlanStateError(f"plan {plan_id!r} is already CONFIRMED")
        if plan.status is PlanStatus.REJECTED:
            raise PlanStateError(f"plan {plan_id!r} was REJECTED; edit a new draft instead")

        report = validate_plan(
            plan,
            stage="confirm",
            storage_probe=self._storage_probe,
            capability_lookup=self._capability_lookup,
            policy_engine=self._policy_engine,
            clock=self._clock,
        )
        self._store.save_validation(report, stage="confirm")
        assert_confirmable(report)

        now = self._clock()
        next_version = self._store.next_version(plan_id)
        confirmed = plan.model_copy(
            update={
                "version": next_version,
                "parent_version": plan.version,
                "status": PlanStatus.CONFIRMED,
                "updated_at": now,
            }
        )
        self._store.save_plan_with_version(
            confirmed,
            self._snapshot(
                confirmed,
                status=PlanStatus.CONFIRMED,
                note=note or "confirmed by user",
                confirmed_at=now,
                confirmed_by=confirmed_by,
            ),
            expected_version=plan.version,
        )
        self._store.save_targets(plan_id, confirmed.version, confirmed.storage.targets)
        return confirmed

    def reject(self, plan_id: str, *, confirmed_by: str, reason: str) -> DownloadPlan:
        """拒绝计划：产生 REJECTED 版本，后续只能派生新草稿。"""
        plan = self._store.get_plan(plan_id)
        if plan.status is PlanStatus.CONFIRMED:
            raise PlanStateError(f"plan {plan_id!r} is CONFIRMED; cannot reject")
        now = self._clock()
        next_version = self._store.next_version(plan_id)
        rejected = plan.model_copy(
            update={
                "version": next_version,
                "parent_version": plan.version,
                "status": PlanStatus.REJECTED,
                "updated_at": now,
            }
        )
        self._store.save_plan_with_version(
            rejected,
            self._snapshot(rejected, status=PlanStatus.REJECTED, note=f"rejected: {reason}"),
            expected_version=plan.version,
        )
        return rejected

    # -- 作业 ------------------------------------------------------------ #
    def create_job(self, plan_id: str) -> JobRecord:
        """为已确认计划创建执行作业记录（真正入队由执行层完成）。

        确认与执行之间策略可能更新，因此这里**再次**执行 Policy；违规时不创建作业。
        """
        plan = self._store.get_plan(plan_id)
        if plan.status is not PlanStatus.CONFIRMED:
            raise PlanStateError(
                f"plan {plan_id!r} is {plan.status.value}; only CONFIRMED plans can be executed"
            )
        if self._policy_engine is not None:
            evaluation = evaluate_download_plan(self._policy_engine, plan)
            if not evaluation.ok:
                raise PlanNotConfirmableError(
                    f"plan {plan_id!r} violates active policies; job was not created",
                    detail={
                        "violations": [item.as_dict() for item in evaluation.violations],
                        "policy_version": evaluation.registry_version,
                    },
                )
        return self._store.create_job(
            job_id=_new_id("job"),
            plan_id=plan.plan_id,
            plan_version=plan.version,
            state="PENDING",
        )

    def mark_job(
        self,
        job_id: str,
        *,
        state: str | None = None,
        acquisition_plan_id: str | None = None,
        error: str | None = None,
    ) -> None:
        """更新作业状态（由执行器/API 调用）。"""
        self._store.update_job(
            job_id, state=state, acquisition_plan_id=acquisition_plan_id, error=error
        )

    def list_jobs(self, *, limit: int = 100) -> list[JobRecord]:
        """列出作业。"""
        return self._store.list_jobs(limit=limit)

    def get_job(self, job_id: str) -> JobRecord:
        """读取作业。"""
        return self._store.get_job(job_id)

    def supersede(self, plan_id: str, *, superseded_by: str) -> DownloadPlan:
        """把旧计划标记为 ``SUPERSEDED``（保留版本历史与已下载文件，不删除证据）。"""
        plan = self._store.get_plan(plan_id)
        if plan.status is PlanStatus.SUPERSEDED:
            return plan
        if plan.status is PlanStatus.REJECTED:
            raise PlanStateError(f"plan {plan_id!r} was REJECTED; it cannot be superseded")
        now = self._clock()
        next_version = self._store.next_version(plan_id)
        superseded = plan.model_copy(
            update={
                "version": next_version,
                "parent_version": plan.version,
                "status": PlanStatus.SUPERSEDED,
                "updated_at": now,
            }
        )
        self._store.save_plan_with_version(
            superseded,
            self._snapshot(
                superseded,
                status=PlanStatus.SUPERSEDED,
                note=f"superseded by {superseded_by}",
            ),
            expected_version=plan.version,
        )
        return superseded

    def _supersede_siblings(self, plan: DownloadPlan) -> None:
        """新计划落库后，把同一科学请求的旧计划标记为被替代（issue #13）。"""
        signature = plan.request_signature()
        for summary in self._store.list_plans(limit=500):
            if summary.plan_id == plan.plan_id:
                continue
            if summary.status in (PlanStatus.SUPERSEDED, PlanStatus.REJECTED):
                continue
            try:
                other = self._store.get_plan(summary.plan_id)
            except Exception:  # 旧数据不可读时不影响新计划
                continue
            if other.request_signature() != signature:
                continue
            self.supersede(summary.plan_id, superseded_by=plan.plan_id)

    # -- 内部 ------------------------------------------------------------ #
    def _snapshot(
        self,
        plan: DownloadPlan,
        *,
        status: PlanStatus,
        note: str | None = None,
        confirmed_at: datetime | None = None,
        confirmed_by: str | None = None,
    ) -> PlanVersion:
        return PlanVersion(
            version_id=_new_id("pv"),
            plan_id=plan.plan_id,
            version=plan.version,
            digest=plan_digest(plan),
            snapshot=self._snapshot_payload(plan),
            status=status,
            created_at=self._clock(),
            confirmed_at=confirmed_at,
            confirmed_by=confirmed_by,
            note=note,
        )

    @staticmethod
    def _snapshot_payload(plan: DownloadPlan) -> dict[str, Any]:
        payload: dict[str, Any] = plan.to_json_dict()
        return payload


def build_studio_service(
    store: StudioStore,
    *,
    storage_probe: StorageProbe | None = default_storage_probe,
    capability_lookup: CapabilityLookup | None = None,
    policy_engine: PolicyEngine | None = None,
) -> PlanStudioService:
    """便捷构造函数（供组合根使用）。"""
    return PlanStudioService(
        store,
        storage_probe=storage_probe,
        capability_lookup=capability_lookup,
        policy_engine=policy_engine,
    )


def selected_targets(plan: DownloadPlan) -> Sequence[StorageTarget]:
    """计划里全部预分配目标（确认后即固定）。"""
    return tuple(plan.storage.targets)


def ensure_confirmable(report: PlanValidationReport) -> None:
    """对外暴露的确认闸门（供 API 在调用 ``confirm`` 前预检）。"""
    assert_confirmable(report)
