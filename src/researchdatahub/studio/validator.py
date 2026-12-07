"""本地计划校验器：AI 产出的计划必须先过这一层，才允许进入执行队列。

校验分三组，顺序固定（越靠前越便宜，先失败先返回可读原因）：

1. **结构组** —— 变量/时空/层级/拆分与存储目标的一致性（纯内存）。
2. **能力组** —— 路线资格、能力状态、变量断言证据（依据 routing 输出，不重新解释）。
3. **环境组** —— 存储根可写、磁盘空间足够（可注入探针，测试不碰真实磁盘）。

严重程度规则（与指令 §0/§3.2 对齐）：

* ``UNKNOWN`` / ``NOT_IMPLEMENTED`` **不当作** ``FAILED``：草稿阶段只给 WARNING，
  让用户知道"还没验证"；确认阶段升级为 ERROR，避免未验证路线进入执行队列。
* 明确 ``UNSUPPORTED`` 的变量是 ERROR，任何阶段都不放行。
"""

from __future__ import annotations

import contextlib
import os
import shutil
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from researchdatahub.core.models import IntegrityCheckKind, VerticalLevelKind
from researchdatahub.policy import PolicyEngine, evaluate_download_plan
from researchdatahub.studio.models import (
    AssertionKind,
    DownloadPlan,
    PlanValidationReport,
    RoutePolicyKind,
    RouteProposal,
    Severity,
    ValidationFinding,
    is_cds_source,
)

__all__ = [
    "CapabilityLookup",
    "PlanStage",
    "StorageProbe",
    "default_storage_probe",
    "plan_digest",
    "probe_storage",
    "validate_plan",
]

PlanStage = Literal["draft", "confirm"]

CapabilityLookup = Callable[[str], Mapping[str, object]]
"""``route_id -> 能力/资格证据`` 的查询函数；由 routing 层装配，测试可注入。"""

StorageProbe = Callable[[str, int], tuple[bool, str]]
"""``(root, required_bytes) -> (writable_and_enough, detail)``。"""

_MIN_TARGET_COUNT: Final[int] = 1


def plan_digest(plan: DownloadPlan) -> str:
    """计划内容摘要（sha256 前 32 hex），用于版本快照与校验报告绑定。"""
    import hashlib

    payload = plan.model_dump_json(exclude={"updated_at", "status"}, exclude_none=False).encode(
        "utf-8"
    )
    return "sha256:" + hashlib.sha256(payload).hexdigest()[:32]


def probe_storage(root: str, required_bytes: int = 0, *, create: bool = True) -> tuple[bool, str]:
    """存储路径探针。

    Parameters
    ----------
    create:
        ``True`` 时创建目录（确认流程需要）；``False`` 时只检查最近的已存在祖先，
        用于"先看看这个路径能不能用"的 UI 探测，不产生副作用。
    """
    path = Path(root).expanduser()
    if not path.is_absolute():
        return False, "存储根不是绝对路径"
    if not create:
        ancestor = path
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        if not ancestor.is_dir():
            return False, "目标路径的祖先不是目录"
        if not os.access(ancestor, os.W_OK):
            return False, f"最近的已存在目录不可写：{ancestor}"
        free = shutil.disk_usage(ancestor).free
        if free - required_bytes < 0:
            return False, f"剩余空间不足：需要 {required_bytes} 字节，可用 {free} 字节"
        return True, f"可用（尚未创建）：{path}，所在卷可用 {free} 字节"

    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"无法创建存储根：{exc}"
    if not path.is_dir():
        return False, "存储根不是目录"
    if not os.access(path, os.W_OK):
        return False, "存储根不可写"
    probe = path / f".rdh-write-probe-{os.getpid()}"
    try:
        probe.write_bytes(b"rdh")
    except OSError as exc:
        return False, f"存储根写入失败：{exc}"
    finally:
        with contextlib.suppress(OSError):  # 删除失败不影响结论
            probe.unlink(missing_ok=True)
    try:
        free = shutil.disk_usage(path).free
    except OSError as exc:
        return False, f"无法读取剩余空间：{exc}"
    if free - required_bytes < 0:
        return False, f"剩余空间不足：需要 {required_bytes} 字节，可用 {free} 字节"
    return True, f"可用 {free} 字节"


def default_storage_probe(root: str, required_bytes: int) -> tuple[bool, str]:
    """真实文件系统探针：根可创建/可写，且剩余空间满足要求。

    只做**不产生业务副作用**的探测：``mkdir(parents=True, exist_ok=True)`` 后写入
    一个随机临时名并立即删除。不会创建计划的目录树（那是确认后执行阶段的事）。
    """
    path = Path(root).expanduser()
    if not path.is_absolute():
        return False, "存储根不是绝对路径"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"无法创建存储根：{exc}"
    if not path.is_dir():
        return False, "存储根不是目录"
    if not os.access(path, os.W_OK):
        return False, "存储根不可写"
    probe = path / f".rdh-write-probe-{os.getpid()}"
    try:
        probe.write_bytes(b"rdh")
    except OSError as exc:
        return False, f"存储根写入失败：{exc}"
    finally:
        with contextlib.suppress(OSError):  # 删除失败不影响结论
            probe.unlink(missing_ok=True)
    try:
        free = shutil.disk_usage(path).free
    except OSError as exc:
        return False, f"无法读取剩余空间：{exc}"
    if free - required_bytes < 0:
        return False, (f"剩余空间不足：需要 {required_bytes} 字节，可用 {free} 字节")
    return True, f"可用 {free} 字节"


def _finding(
    code: str,
    message: str,
    severity: Severity,
    *,
    field: str | None = None,
    hint: str | None = None,
) -> ValidationFinding:
    return ValidationFinding(code=code, message=message, severity=severity, field=field, hint=hint)


def _validate_structure(plan: DownloadPlan) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []

    if not plan.variables:
        findings.append(
            _finding(
                "plan.no_variables",
                "计划没有声明任何变量",
                Severity.ERROR,
                field="variables",
                hint="至少指定一个变量；若需求不明确，让 AI 向用户澄清而不是猜测",
            )
        )

    names = [variable.name for variable in plan.variables]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        findings.append(
            _finding(
                "plan.duplicate_variables",
                f"变量重复声明：{', '.join(duplicates)}",
                Severity.ERROR,
                field="variables",
            )
        )

    if plan.vertical.kind is not VerticalLevelKind.NONE and not plan.vertical.levels:
        findings.append(
            _finding(
                "plan.missing_levels",
                "声明了垂直维度但没有给层级列表",
                Severity.ERROR,
                field="vertical",
            )
        )

    if plan.vertical.kind is VerticalLevelKind.NONE and plan.vertical.levels:
        findings.append(
            _finding(
                "plan.levels_without_kind",
                "层级列表存在但垂直类型为 none",
                Severity.ERROR,
                field="vertical",
            )
        )

    target_count = len(plan.storage.targets)
    if target_count < _MIN_TARGET_COUNT:
        findings.append(
            _finding(
                "storage.no_targets",
                "存储规划没有产生任何目标",
                Severity.ERROR,
                field="storage.targets",
            )
        )
    elif target_count != plan.split.request_count:
        findings.append(
            _finding(
                "plan.split_mismatch",
                f"拆分声明 {plan.split.request_count} 个请求，但存储规划有 {target_count} 个目标",
                Severity.ERROR,
                field="split.request_count",
                hint="请求数与目标必须一一对应，否则下载完成时无法确定落盘位置",
            )
        )

    estimated = sum(target.expected_bytes for target in plan.storage.targets)
    if estimated != plan.storage.estimated_bytes:
        findings.append(
            _finding(
                "storage.size_mismatch",
                "存储目标大小之和与存储规划总量不一致",
                Severity.ERROR,
                field="storage.estimated_bytes",
            )
        )
    if plan.split.estimated_bytes != plan.storage.estimated_bytes:
        findings.append(
            _finding(
                "plan.estimate_mismatch",
                "请求拆分估算与存储规划估算不一致",
                Severity.ERROR,
                field="split.estimated_bytes",
            )
        )

    if not plan.checks:
        findings.append(
            _finding(
                "plan.no_checks",
                "计划没有声明任何完整性检查",
                Severity.WARNING,
                field="checks",
                hint="至少保留 size_match 与 checksum_match，否则无法证明文件完整",
            )
        )
    elif IntegrityCheckKind.CHECKSUM_MATCH not in plan.checks:
        findings.append(
            _finding(
                "plan.no_checksum",
                "计划未包含校验和比对",
                Severity.WARNING,
                field="checks",
                hint="数据源提供校验和时应启用 checksum_match",
            )
        )

    if plan.storage.root.startswith("~"):
        findings.append(
            _finding(
                "storage.tilde_root",
                "存储根使用了 ~ 简写；执行时会展开，但请确认它指向你预期的磁盘",
                Severity.INFO,
                field="storage.root",
            )
        )

    return findings


_CAPABILITY_UNKNOWN: Final[frozenset[str]] = frozenset(
    {"UNKNOWN", "NOT_TESTED", "not_tested", "unknown", "NOT_IMPLEMENTED", "not_implemented"}
)
_QUALIFICATION_READY: Final[frozenset[str]] = frozenset({"QUALIFIED", "qualified"})


def _evidence_value(evidence: Mapping[str, object], key: str) -> str | None:
    value = evidence.get(key)
    return None if value is None else str(value)


def _validate_claim_against_local_evidence(
    plan: DownloadPlan,
    selected: RouteProposal,
    *,
    stage: PlanStage,
    capability_lookup: CapabilityLookup | None,
) -> list[ValidationFinding]:
    """计划自报的路线资格必须与本地证据一致；没有证据就视为未验证。

    这是确认闸门的核心：``POST /plans/drafts`` 可以携带任意字符串，若只信任计划自身，
    任何人都能写 ``QUALIFIED`` 通过确认。因此 API 层必须注入 registry 查询函数。
    """
    if capability_lookup is None:
        return []
    route_id = selected.route_id
    claimed_qualification = selected.qualification
    claimed_capability = selected.capability_status
    evidence = capability_lookup(route_id) or {}
    actual_qualification = _evidence_value(evidence, "qualification")
    actual_capability = _evidence_value(evidence, "capability_status")

    if actual_qualification is None or actual_capability is None:
        return [
            _finding(
                "route.unverified_route",
                f"路线 {route_id} 没有本地资格证据（未 probe/qualify 或经验已过期）",
                Severity.ERROR if stage == "confirm" else Severity.WARNING,
                field="routes",
                hint="先执行 route probe / qualification；计划里自报的资格不作为证据",
            )
        ]

    mismatches: list[str] = []
    # route_id 只是索引；资格证据必须绑定到完整的 dataset/source/transport/adapter
    # 身份，否则可以拿另一条已资格化的 route 记录冒充新组合。
    identity = {
        "source_id": selected.source_id,
        "dataset_id": selected.dataset_id,
        "transport": selected.transport,
        "adapter": selected.adapter,
    }
    for field, claimed in identity.items():
        actual_identity = _evidence_value(evidence, field)
        if actual_identity is None:
            mismatches.append(f"{field}: 本地证据缺少该字段（无法绑定）")
        elif actual_identity != claimed:
            mismatches.append(f"{field}: 计划声明 {claimed}，本地记录 {actual_identity}")
    # routing 的枚举是小写（qualified/pass），计划里可能以大写书写；比较时归一化，
    # 但报告里保留双方原始写法，便于排查。
    if actual_qualification.upper() != claimed_qualification.upper():
        mismatches.append(
            f"qualification: 计划声明 {claimed_qualification}，本地记录 {actual_qualification}"
        )
    if actual_capability.upper() != claimed_capability.upper():
        mismatches.append(
            f"capability: 计划声明 {claimed_capability}，本地记录 {actual_capability}"
        )
    if mismatches:
        return [
            _finding(
                "route.claim_mismatch",
                "计划自报的路线状态与本地证据不一致：" + "；".join(mismatches),
                Severity.ERROR,
                field="routes",
                hint="重新从本地 discovery 生成计划，或重新执行 probe/qualification",
            )
        ]
    if actual_qualification.upper() not in _QUALIFICATION_READY:
        return [
            _finding(
                "route.evidence_not_qualified",
                f"本地记录显示路线 {route_id} 尚未获得资格（{actual_qualification}）",
                Severity.ERROR if stage == "confirm" else Severity.WARNING,
                field="routes",
            )
        ]
    return []


def _validate_capability(
    plan: DownloadPlan,
    *,
    stage: PlanStage,
    capability_lookup: CapabilityLookup | None,
) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    selected = plan.selected_route

    if selected is None:
        findings.append(
            _finding(
                "route.none_selected",
                "计划没有选定传输路线",
                Severity.ERROR,
                field="routes",
                hint="先执行 route discovery/evaluate，再在计划里标记 selected=true",
            )
        )
    else:
        if selected.capability_status in _CAPABILITY_UNKNOWN:
            findings.append(
                _finding(
                    "route.capability_unknown",
                    (
                        f"已选路线 {selected.route_id} 的能力状态为 "
                        f"{selected.capability_status}，尚未验证"
                    ),
                    Severity.ERROR if stage == "confirm" else Severity.WARNING,
                    field="routes",
                    hint="运行 route probe/qualify 后再确认；UNKNOWN 不等于 FAILED",
                )
            )
        if selected.qualification not in _QUALIFICATION_READY:
            severity = Severity.ERROR if stage == "confirm" else Severity.WARNING
            findings.append(
                _finding(
                    "route.not_qualified",
                    f"已选路线 {selected.route_id} 的资格状态为 {selected.qualification}",
                    severity,
                    field="routes",
                    hint="路线必须先通过 capability + probe + benchmark 的资格验证",
                )
            )
        if plan.policy is RoutePolicyKind.CDS_RESTRICTED and is_cds_source(selected.source_id):
            findings.append(
                _finding(
                    "policy.cds_restricted_violation",
                    "策略禁止 CDS，但已选路线来自 CDS",
                    Severity.ERROR,
                    field="policy",
                    hint="改成 bulk-first，或由用户显式切换策略",
                )
            )
        if plan.policy is RoutePolicyKind.USER_PINNED and not selected.selected:
            findings.append(
                _finding(
                    "policy.user_pinned_unselected",
                    "用户指定路线策略下没有显式指定路线",
                    Severity.ERROR,
                    field="policy",
                )
            )
        findings.extend(
            _validate_claim_against_local_evidence(
                plan, selected, stage=stage, capability_lookup=capability_lookup
            )
        )
        if is_cds_source(selected.source_id) and not any(
            not is_cds_source(route.source_id) for route in plan.routes
        ):
            findings.append(
                _finding(
                    "policy.cds_only_candidate",
                    "CDS 是唯一候选路线；确认后请求会提交给 CDS",
                    Severity.WARNING,
                    field="policy",
                    hint="若存在批量镜像，请先发现并验证；否则请明确接受 CDS 请求",
                )
            )

    unsupported = [
        assertion for assertion in plan.assertions if assertion.kind is AssertionKind.UNSUPPORTED
    ]
    if unsupported:
        detail = "；".join(f"{item.topic}: {item.statement}" for item in unsupported[:5])
        findings.append(
            _finding(
                "capability.unsupported",
                f"存在已确认不支持的需求维度：{detail}",
                Severity.ERROR,
                field="assertions",
                hint="移除该维度，或更换数据源/产品",
            )
        )

    pending = [
        assertion
        for assertion in plan.assertions
        if assertion.kind is AssertionKind.NEEDS_CONFIRMATION
    ]
    if pending:
        detail = "；".join(f"{item.topic}: {item.statement}" for item in pending[:5])
        findings.append(
            _finding(
                "plan.needs_confirmation",
                f"有 {len(pending)} 项关键参数待人工确认：{detail}",
                Severity.ERROR if stage == "confirm" else Severity.WARNING,
                field="assertions",
                hint="逐项确认或补充证据后再确认计划",
            )
        )

    if not plan.routes:
        findings.append(
            _finding(
                "route.no_candidates",
                "计划没有任何候选路线",
                Severity.ERROR,
                field="routes",
                hint="候选路线为空通常意味着数据源未注册或 discovery 未执行",
            )
        )

    return findings


def _validate_environment(
    plan: DownloadPlan, *, storage_probe: StorageProbe | None
) -> list[ValidationFinding]:
    if storage_probe is None:
        return []
    required = plan.storage.estimated_bytes + plan.storage.free_space_floor_bytes
    ok, detail = storage_probe(plan.storage.root, required)
    if ok:
        return [
            _finding(
                "storage.path_ok",
                f"存储根可用：{detail}",
                Severity.INFO,
                field="storage.root",
            )
        ]
    return [
        _finding(
            "storage.path_unusable",
            f"存储根不可用：{detail}",
            Severity.ERROR,
            field="storage.root",
            hint="切换到有权限且空间充足的本地磁盘/外置盘/NAS 挂载点",
        )
    ]


def validate_plan(
    plan: DownloadPlan,
    *,
    stage: PlanStage = "confirm",
    storage_probe: StorageProbe | None = None,
    capability_lookup: CapabilityLookup | None = None,
    policy_engine: PolicyEngine | None = None,
    clock: Callable[[], datetime] | None = None,
) -> PlanValidationReport:
    """执行完整校验并返回报告；不修改计划。

    Parameters
    ----------
    stage:
        ``draft`` 允许"尚未验证"以 WARNING 形式通过；``confirm`` 要求路线已资格验证。
    storage_probe:
        默认 ``None`` 表示不检查环境（纯逻辑校验）；API/确认流程应传
        :func:`default_storage_probe`。
    policy_engine:
        提供时追加 Policy 硬约束/软建议；硬违规是 ERROR，确认闸门会拒绝。
    """
    if stage not in ("draft", "confirm"):
        raise ValueError(f"unknown stage {stage!r}")

    findings: list[ValidationFinding] = []
    findings.extend(_validate_structure(plan))
    findings.extend(_validate_capability(plan, stage=stage, capability_lookup=capability_lookup))
    findings.extend(_validate_environment(plan, storage_probe=storage_probe))
    if policy_engine is not None:
        findings.extend(_validate_policy(plan, policy_engine))

    passed = not any(item.severity is Severity.ERROR for item in findings)
    now = (clock or (lambda: datetime.now(UTC)))()
    return PlanValidationReport(
        plan_id=plan.plan_id,
        plan_digest=plan_digest(plan),
        passed=passed,
        findings=findings,
        validated_at=now,
    )


def _validate_policy(plan: DownloadPlan, engine: PolicyEngine) -> list[ValidationFinding]:
    """把 Policy 求值结果翻成校验结论：硬违规 ERROR，软建议 WARNING。"""
    evaluation = evaluate_download_plan(engine, plan)
    findings: list[ValidationFinding] = []
    for violation in evaluation.violations:
        findings.append(
            _finding(
                "policy_violation",
                (
                    f"{violation.reason}（policy={violation.policy_id}, "
                    f"requested={violation.requested}, allowed={violation.allowed}）"
                ),
                Severity.ERROR,
                field=violation.field,
                hint="按 violations 修正拆分窗口/并发/数据源，或调整策略后重新校验。",
            )
        )
    for advisory in evaluation.advisories:
        findings.append(
            _finding(
                "policy_advisory",
                str(advisory.get("reason", "policy advisory")),
                Severity.WARNING,
                field=str(advisory.get("field", "")) or None,
            )
        )
    return findings


def assert_confirmable(report: PlanValidationReport) -> None:
    """确认闸门：报告未通过时抛出带全部错误码的异常。

    Raises
    ------
    PlanNotConfirmableError
        ``report.passed`` 为 False。
    """
    from researchdatahub.studio.errors import PlanNotConfirmableError

    if report.passed:
        return
    codes = ", ".join(item.code for item in report.errors)
    raise PlanNotConfirmableError(
        f"plan {report.plan_id!r} failed validation: {codes}",
        detail={"codes": [item.code for item in report.errors]},
    )


def sequence_digest(findings: Sequence[ValidationFinding]) -> str:
    """校验结论序列摘要（用于日志去重，不参与计划指纹）。"""
    import hashlib

    payload = "|".join(f"{item.code}:{item.severity.value}" for item in findings)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
