"""Download Plan 的不可变契约模型。

设计原则与 ``core.models`` 一致，并额外满足 RDH 2.0 的两条硬约束：

1. **证据分级**：每条关于数据源的断言都必须带 :class:`AssertionKind`，
   ``UNKNOWN`` 永远不能折叠成 ``FAILED``。
2. **路径先行**：:class:`StorageTarget` 在计划确认前就确定，下载阶段不允许再临时决定
   文件落在哪里。
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from researchdatahub.core.models import (
    GridSpec,
    Identifier,
    IntegrityCheckKind,
    JsonValue,
    NonEmptyStr,
    Priority,
    SpatialExtent,
    TemporalExtent,
    VariableSpec,
    VerticalLevels,
)

CDS_SOURCE_IDS: frozenset[str] = frozenset(
    {"cds", "copernicus-cds", "copernicus", "cdse", "copernicus-dataspace"}
)
"""被视为 Copernicus CDS 系的 source id；仅用于策略判断，不用于科学等价判定。"""


def is_cds_source(source_id: str) -> bool:
    """Source 是否属于 CDS 系（大小写不敏感）。"""
    return source_id.strip().lower() in CDS_SOURCE_IDS


__all__ = [
    "AIProviderConfig",
    "AITrace",
    "AssertionKind",
    "DownloadPlan",
    "ExecutionSpec",
    "PlanAssertion",
    "PlanStatus",
    "PlanValidationReport",
    "PlanVersion",
    "ProviderProtocol",
    "RequestSplit",
    "RoutePolicyKind",
    "RouteProposal",
    "Severity",
    "StoragePlan",
    "StorageTarget",
    "ValidationFinding",
    "is_cds_source",
]

PLAN_SCHEMA_VERSION: Literal["1.0"] = "1.0"

_PlannerId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{1,62}$")]
_ModelName = Annotated[str, StringConstraints(min_length=1, max_length=128, strip_whitespace=True)]
_RelativeDirectory = Annotated[
    str, StringConstraints(min_length=1, max_length=512, strip_whitespace=True)
]


def _utc(value: datetime) -> datetime:
    """把 datetime 规整为 UTC；naive 时间被拒绝。"""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError("datetime must be timezone-aware (use datetime(..., tzinfo=UTC))")
    return value.astimezone(UTC)


def _check_schema_version(value: str) -> str:
    if value != PLAN_SCHEMA_VERSION:
        raise ValueError(
            f"unsupported plan schema_version {value!r}; this build only reads "
            f"{PLAN_SCHEMA_VERSION!r}"
        )
    return value


class _PlanModel(BaseModel):
    """计划契约公共配置：不可变、拒绝未知字段、版本可校验。"""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        str_strip_whitespace=True,
        validate_default=True,
        use_enum_values=False,
    )

    schema_version: Literal["1.0"] = PLAN_SCHEMA_VERSION

    @field_validator("schema_version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return _check_schema_version(value)

    def to_json_dict(self) -> dict[str, object]:
        """稳定的 JSON 友好字典，用于落库与前端展示。"""
        return self.model_dump(mode="json")

    def fingerprint(self) -> str:
        """内容指纹（sha256 前 16 hex），用于版本去重与审计。"""
        import hashlib

        payload = self.model_dump_json().encode("utf-8")
        return "sha256-16:" + hashlib.sha256(payload).hexdigest()[:16]

    def request_signature(self) -> str:
        """科学请求签名：只含"要什么数据"，不含校验规则、版本或展示字段。

        同一份数据需求因校验规则修正而重新规划时，签名保持不变，旧计划才能被识别为
        被替代（issue #13）。存储位置、执行策略与 AI 轨迹不参与签名。
        """
        import hashlib
        import json

        payload = self.model_dump(
            mode="json",
            include={
                "dataset_id",
                "product",
                "product_type",
                "time_definition",
                "variables",
                "temporal",
                "spatial",
                "grid",
                "vertical",
            },
        )
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return "sig-" + hashlib.sha256(encoded).hexdigest()[:16]


# --------------------------------------------------------------------------- #
# 枚举
# --------------------------------------------------------------------------- #
class PlanStatus(StrEnum):
    """计划的生命周期。只有 ``VALIDATED`` 才能被确认。"""

    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"


class AssertionKind(StrEnum):
    """计划中每条事实的证据等级。前端必须据此区分颜色/图标，不得混为一谈。

    * ``VERIFIED``：本地探测或已完成的路线资格验证给出了证据。
    * ``DECLARED``：数据源文档/目录**声明**支持，但本地未验证。
    * ``INFERRED``：由上下文推断（例如按命名规则猜测文件布局），需人工确认。
    * ``UNSUPPORTED``：已确认目标数据源不支持该维度。
    * ``NEEDS_CONFIRMATION``：关键参数缺失或冲突，必须由用户决定。
    """

    VERIFIED = "VERIFIED"
    DECLARED = "DECLARED"
    INFERRED = "INFERRED"
    UNSUPPORTED = "UNSUPPORTED"
    NEEDS_CONFIRMATION = "NEEDS_CONFIRMATION"


class RoutePolicyKind(StrEnum):
    """路线选择策略。默认 ``BULK_FIRST``，CDS 不再是隐式默认。"""

    BULK_FIRST = "bulk-first"
    OFFICIAL_FIRST = "official-first"
    USER_PINNED = "user-pinned"
    BEST_QUALIFIED = "best-qualified"
    CDS_RESTRICTED = "cds-restricted"


class ProviderProtocol(StrEnum):
    """AI 服务协议族。只实现两种线协议，具体厂商通过 ``base_url`` + ``model`` 区分。"""

    OPENAI_COMPATIBLE = "openai-compatible"
    ANTHROPIC_COMPATIBLE = "anthropic-compatible"


class Severity(StrEnum):
    """校验结论的严重程度。``ERROR`` 阻止确认，``WARNING`` 需用户知情。"""

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


# --------------------------------------------------------------------------- #
# 计划组成
# --------------------------------------------------------------------------- #
class PlanAssertion(_PlanModel):
    """一条关于数据源/数据的断言及其证据等级。"""

    topic: NonEmptyStr = Field(max_length=128, description="断言主题，如 'spatial_resolution'")
    statement: NonEmptyStr = Field(max_length=1024)
    kind: AssertionKind
    evidence: list[NonEmptyStr] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def _verified_needs_evidence(self) -> Self:
        if self.kind is AssertionKind.VERIFIED and not self.evidence:
            raise ValueError("VERIFIED assertion must carry at least one evidence entry")
        return self


class RouteProposal(_PlanModel):
    """候选传输路线。``qualification`` 直接取 routing 层结论，不做二次解释。"""

    route_id: Identifier
    source_id: Identifier
    dataset_id: Identifier
    transport: NonEmptyStr = Field(max_length=64)
    adapter: NonEmptyStr = Field(max_length=64)
    qualification: NonEmptyStr = Field(
        max_length=64,
        description="routing 层的 qualification 原值；未知就是 UNKNOWN，不得改写为 FAILED",
    )
    capability_status: NonEmptyStr = Field(
        max_length=64, description="PASS / PARTIAL / UNKNOWN / NOT_IMPLEMENTED 原值"
    )
    selected: bool = False
    reason: NonEmptyStr = Field(max_length=1024)

    @model_validator(mode="after")
    def _single_reason(self) -> Self:
        if self.selected and "not selected" in self.reason.lower():
            raise ValueError("selected route must not state 'not selected' in reason")
        return self


class RequestSplit(_PlanModel):
    """请求拆分方案与规模估算。数字来自本地估算，不冒充远端事实。"""

    granularity: NonEmptyStr = Field(
        max_length=64, description="拆分粒度，如 'year-variable' / 'year-month-variable'"
    )
    request_count: int = Field(ge=0, le=1_000_000)
    file_count: int = Field(ge=0, le=1_000_000)
    estimated_bytes: int = Field(ge=0)
    notes: list[NonEmptyStr] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def _file_count_bounded(self) -> Self:
        if self.file_count > self.request_count and self.request_count > 0:
            raise ValueError("file_count cannot exceed request_count for this contract version")
        return self


class StorageTarget(_PlanModel):
    """一个请求在执行前就已确定的目标位置。"""

    target_id: Identifier
    request_key: NonEmptyStr = Field(
        max_length=256, description="稳定请求键，用于把 worker 结果映射回目标"
    )
    relative_dir: _RelativeDirectory = Field(
        description="相对存储根的数据目录，不允许绝对路径或 '..'"
    )
    file_name: NonEmptyStr = Field(max_length=512)
    expected_bytes: int = Field(ge=0)

    @field_validator("relative_dir")
    @classmethod
    def _no_escape(cls, value: str) -> str:
        normalized = value.replace("\\", "/").strip("/")
        if normalized != value.strip("/"):
            raise ValueError("relative_dir must not start with '/' or contain '\\'")
        if any(part in ("", ".", "..") for part in normalized.split("/")):
            raise ValueError("relative_dir must not contain empty, '.' or '..' segments")
        return normalized

    @field_validator("file_name")
    @classmethod
    def _plain_file_name(cls, value: str) -> str:
        if "/" in value or "\\" in value or value in (".", ".."):
            raise ValueError("file_name must be a plain name without path separators")
        return value


class StoragePlan(_PlanModel):
    """计划阶段的目录与文件命名方案。实际可用空间由校验报告单独记录（会变化）。"""

    root: NonEmptyStr = Field(max_length=1024, description="存储根（绝对路径或 ~ 展开前值）")
    dataset_dir_template: NonEmptyStr = Field(
        max_length=256, description="数据集目录模板，如 '{dataset}/{variable}/{year}'"
    )
    file_name_template: NonEmptyStr = Field(
        max_length=256, description="文件名模板，如 '{variable}_{year}{month:02d}.nc'"
    )
    targets: list[StorageTarget] = Field(default_factory=list, max_length=100_000)
    estimated_bytes: int = Field(ge=0)
    free_space_floor_bytes: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _targets_unique(self) -> Self:
        keys = [target.request_key for target in self.targets]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate request_key in storage targets")
        paths = [f"{target.relative_dir}/{target.file_name}" for target in self.targets]
        if len(set(paths)) != len(paths):
            raise ValueError("duplicate storage path in storage targets")
        return self


class ExecutionSpec(_PlanModel):
    """执行策略。与下载引擎参数一一对应，确认后不再由 AI 修改。"""

    workers: int = Field(default=4, ge=1, le=64)
    per_source_limit: int = Field(default=2, ge=1, le=32)
    max_attempts: int = Field(default=3, ge=1, le=32)
    backoff_seconds: float = Field(default=5.0, gt=0, le=3600)
    priority: Priority = Priority.NORMAL

    @model_validator(mode="after")
    def _limit_not_above_workers(self) -> Self:
        if self.per_source_limit > self.workers:
            raise ValueError("per_source_limit cannot exceed workers")
        return self


class AIProviderConfig(_PlanModel):
    """AI 服务配置。**只保存凭据引用**，明文 Key 在 :mod:`secrets` 里单独存放。

    ``base_url`` 只允许 http/https；``api_key_ref`` 形如 ``keyring:rdh:<id>`` 或
    ``file:<id>``，即使配置泄露也无法直接还原密钥。
    """

    provider_id: Identifier
    label: NonEmptyStr = Field(max_length=128)
    protocol: ProviderProtocol
    base_url: NonEmptyStr = Field(max_length=512)
    default_model: NonEmptyStr = Field(max_length=128)
    models: list[NonEmptyStr] = Field(default_factory=list, max_length=64)
    api_key_ref: NonEmptyStr | None = Field(default=None, max_length=256)
    timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    max_output_tokens: int | None = Field(default=None, ge=1, le=200_000)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    supports_temperature: bool = True
    created_at: datetime
    updated_at: datetime

    @field_validator("base_url")
    @classmethod
    def _http_only(cls, value: str) -> str:
        lowered = value.lower()
        if not lowered.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        parsed = urlsplit(value)
        if not parsed.hostname:
            raise ValueError("base_url must include a host")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("base_url must not embed credentials (user:password@host)")
        return value.rstrip("/")

    @field_validator("created_at", "updated_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _models_include_default(self) -> Self:
        if self.models and self.default_model not in self.models:
            raise ValueError("default_model must be listed in models")
        if self.supports_temperature is False and self.temperature is not None:
            raise ValueError("temperature must be null when supports_temperature is false")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be >= created_at")
        return self


class AITrace(_PlanModel):
    """计划由谁生成。只记录标识，不记录任何凭据。"""

    provider_id: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)
    conversation_id: str | None = Field(default=None, max_length=64)
    prompt_digest: str | None = Field(default=None, max_length=80)
    generated_at: datetime
    assistant_message: str | None = Field(default=None, max_length=8000)

    @field_validator("generated_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)


# --------------------------------------------------------------------------- #
# 计划本体
# --------------------------------------------------------------------------- #
class DownloadPlan(_PlanModel):
    """AI 生成、人类审核、本地校验的下载计划。

    这是 RDH 2.0 的核心实体：它把"要什么"（科学需求）、"从哪取"（路线）、
    "存哪里"（存储规划）与"怎么下"（执行策略）冻结在一份可审计文档里。
    """

    plan_id: Identifier
    version: int = Field(default=1, ge=1)
    parent_version: int | None = Field(default=None, ge=1)
    status: PlanStatus = PlanStatus.DRAFT
    title: NonEmptyStr = Field(max_length=256)
    dataset_id: Identifier
    dataset_version: str | None = Field(default=None, max_length=64)
    product: str | None = Field(
        default=None, max_length=128, description="产品族，如 'ERA5'；缺省时用 dataset_id"
    )
    product_type: str = Field(
        default="unspecified", max_length=64, description="产品类型，如 'reanalysis'"
    )
    time_definition: str = Field(
        default="utc", max_length=64, description="时间定义/步长约定，如 'utc_hourly'"
    )
    variables: list[VariableSpec] = Field(default_factory=list, max_length=256)
    temporal: TemporalExtent
    spatial: SpatialExtent
    grid: GridSpec = Field(default_factory=GridSpec)
    vertical: VerticalLevels
    routes: list[RouteProposal] = Field(default_factory=list, max_length=32)
    split: RequestSplit
    storage: StoragePlan
    execution: ExecutionSpec = Field(default_factory=ExecutionSpec)
    checks: list[IntegrityCheckKind] = Field(
        default_factory=lambda: [IntegrityCheckKind.SIZE_MATCH, IntegrityCheckKind.CHECKSUM_MATCH]
    )
    assertions: list[PlanAssertion] = Field(default_factory=list, max_length=128)
    policy: RoutePolicyKind = RoutePolicyKind.BULK_FIRST
    ai_trace: AITrace
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.parent_version is not None and self.parent_version >= self.version:
            raise ValueError("parent_version must be < version")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be >= created_at")
        selected = [route for route in self.routes if route.selected]
        if len(selected) > 1:
            raise ValueError("at most one route may be selected")
        if self.status is PlanStatus.CONFIRMED and not selected:
            raise ValueError("a confirmed plan must have exactly one selected route")
        dataset_of_routes = {route.dataset_id for route in self.routes}
        if dataset_of_routes and dataset_of_routes != {self.dataset_id}:
            raise ValueError("route dataset_id must match plan dataset_id")
        request_keys = {target.request_key for target in self.storage.targets}
        if self.status is PlanStatus.CONFIRMED and len(request_keys) != self.split.request_count:
            raise ValueError(
                "confirmed plan requires one storage target per request "
                f"({len(request_keys)} targets vs {self.split.request_count} requests)"
            )
        return self

    @property
    def selected_route(self) -> RouteProposal | None:
        """已选中的唯一路线（未选则为 ``None``）。"""
        for route in self.routes:
            if route.selected:
                return route
        return None


# --------------------------------------------------------------------------- #
# 校验与版本
# --------------------------------------------------------------------------- #
class ValidationFinding(_PlanModel):
    """一条校验结论。``code`` 稳定，供前端与自动化判断使用。"""

    code: NonEmptyStr = Field(max_length=64)
    message: NonEmptyStr = Field(max_length=1024)
    severity: Severity
    field: str | None = Field(default=None, max_length=128)
    hint: str | None = Field(default=None, max_length=512)


class PlanValidationReport(_PlanModel):
    """本地校验报告。只有 ``passed=True`` 的计划才能确认。"""

    plan_id: Identifier
    plan_digest: str = Field(min_length=8, max_length=80)
    passed: bool
    findings: list[ValidationFinding] = Field(default_factory=list, max_length=256)
    validated_at: datetime

    @field_validator("validated_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _passed_consistency(self) -> Self:
        errors = [finding for finding in self.findings if finding.severity is Severity.ERROR]
        if self.passed and errors:
            raise ValueError("passed report cannot contain ERROR findings")
        return self

    @property
    def errors(self) -> tuple[ValidationFinding, ...]:
        """全部 ERROR 级结论。"""
        return tuple(f for f in self.findings if f.severity is Severity.ERROR)


class PlanVersion(_PlanModel):
    """计划的不可变历史快照，用于审计与回滚审查。"""

    version_id: Identifier
    plan_id: Identifier
    version: int = Field(ge=1)
    digest: str = Field(min_length=8, max_length=80)
    snapshot: dict[str, JsonValue]
    status: PlanStatus
    created_at: datetime
    confirmed_at: datetime | None = None
    confirmed_by: str | None = Field(default=None, max_length=128)
    note: str | None = Field(default=None, max_length=1024)

    @field_validator("created_at", "confirmed_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value)

    @model_validator(mode="after")
    def _confirm_consistency(self) -> Self:
        if self.status is PlanStatus.CONFIRMED and self.confirmed_at is None:
            raise ValueError("CONFIRMED plan version requires confirmed_at")
        if self.status is not PlanStatus.CONFIRMED and self.confirmed_at is not None:
            raise ValueError("only CONFIRMED plan versions may carry confirmed_at")
        return self
