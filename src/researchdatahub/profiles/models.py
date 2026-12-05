"""Scientific Profile 的数据模型。

设计要点
--------
1. **Provenance 不是装饰**：每个可影响科学结论的字段都应能追溯来源。全局
   ``provenance`` 映射用点路径（如 ``spatial.regions.tp``）标注来源；``evidence``
   保存可复核的证据说明。
2. **验证状态有硬约束**：``VERIFIED`` 必须有 ``last_verified_at``，防止"创建即 verified"
   的自我认证。``AGENT_PROPOSED`` 的字段可以存在于草稿，但不得静默变成权威事实。
3. **未知字段拒绝**：Profile 由 Agent 创建，拼写错误必须立即失败，而不是被忽略。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from researchdatahub.core.models import Identifier, VariableName, _utc

__all__ = [
    "AcquisitionPreset",
    "Bounds",
    "DatasetRef",
    "FieldEvidence",
    "FormatPreset",
    "Profile",
    "Provenance",
    "Region",
    "SpatialPreset",
    "TemporalPreset",
    "VariableMapping",
    "VerificationStatus",
    "VerticalPreset",
]


class Provenance(StrEnum):
    """字段来源。Agent 猜测必须显式标注，不能伪装成权威事实。"""

    USER_CONFIRMED = "USER_CONFIRMED"
    PROJECT_INHERITED = "PROJECT_INHERITED"
    DATASET_METADATA = "DATASET_METADATA"
    OFFICIAL_DOCUMENTATION = "OFFICIAL_DOCUMENTATION"
    OBSERVED_IN_EXECUTION = "OBSERVED_IN_EXECUTION"
    AGENT_PROPOSED = "AGENT_PROPOSED"
    UNKNOWN = "UNKNOWN"


class VerificationStatus(StrEnum):
    """Profile 生命周期状态。``VERIFIED`` 不等于"用过一次"。"""

    DRAFT = "draft"
    VALIDATED = "validated"
    VERIFIED = "verified"
    DEPRECATED = "deprecated"
    SUPERSEDED = "superseded"


class _ProfileModel(BaseModel):
    """Profile 家族的公共配置。"""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        str_strip_whitespace=True,
        validate_default=True,
        use_enum_values=False,
    )


class Bounds(_ProfileModel):
    """一个纬度或经度区间（度）。"""

    min: float
    max: float

    @model_validator(mode="after")
    def _ordered(self) -> Bounds:
        if self.min >= self.max:
            raise ValueError("min must be < max")
        return self


class Region(_ProfileModel):
    """命名研究区域。经纬度顺序与 :class:`~researchdatahub.core.models.SpatialExtent` 一致。"""

    latitude: Bounds
    longitude: Bounds

    @field_validator("latitude")
    @classmethod
    def _lat_range(cls, value: Bounds) -> Bounds:
        if value.min < -90.0 or value.max > 90.0:
            raise ValueError("latitude must be within [-90, 90]")
        return value

    @field_validator("longitude")
    @classmethod
    def _lon_range(cls, value: Bounds) -> Bounds:
        if value.min < -180.0 or value.max > 180.0:
            raise ValueError("longitude must be within [-180, 180]")
        return value


class DatasetRef(_ProfileModel):
    """Profile 指向的逻辑数据集。"""

    dataset_id: Identifier
    name: str = Field(min_length=1, max_length=256)
    product_family: str | None = Field(default=None, max_length=128)
    dataset_version: str = Field(default="unknown", max_length=64)
    provider: str | None = Field(default=None, max_length=128)


class VariableMapping(_ProfileModel):
    """一个科学变量及其（可选的）数据源原生名称映射。"""

    name: VariableName
    units: str | None = Field(default=None, max_length=128)
    long_name: str | None = Field(default=None, max_length=256)
    source_names: dict[str, str] = Field(default_factory=dict)

    @field_validator("source_names")
    @classmethod
    def _plain_mapping(cls, value: dict[str, str]) -> dict[str, str]:
        for source_id, source_name in value.items():
            if not source_id.strip() or not source_name.strip():
                raise ValueError("source_names keys and values must be non-empty")
        return value


class TemporalPreset(_ProfileModel):
    """时间分辨率与约束（不是具体时间范围；范围由当前任务给出）。"""

    resolution: str | None = Field(default=None, max_length=64)
    constraints: dict[str, str] = Field(default_factory=dict)


class SpatialPreset(_ProfileModel):
    """水平分辨率与命名区域。"""

    resolution_degrees: float | None = Field(default=None, gt=0, le=10)
    regions: dict[str, Region] = Field(default_factory=dict)


class VerticalPreset(_ProfileModel):
    """垂直层配置：层类型 + 层数或显式层值。"""

    kind: str = Field(default="none", max_length=64)
    levels: int | list[float] | None = Field(
        default=None, description="层数（int）或显式层值列表（list[float]）"
    )

    @field_validator("levels")
    @classmethod
    def _sane_levels(cls, value: int | list[float] | None) -> int | list[float] | None:
        if isinstance(value, int) and value < 1:
            raise ValueError("level count must be >= 1")
        if isinstance(value, list) and not value:
            raise ValueError("explicit level list must not be empty")
        return value


class FormatPreset(_ProfileModel):
    """输出格式偏好。"""

    format: str = Field(default="netcdf", max_length=64)
    notes: str | None = Field(default=None, max_length=512)


class AcquisitionPreset(_ProfileModel):
    """采集偏好：只是建议；硬限制由 Policy Engine 决定。"""

    preferred_source: str | None = Field(default=None, max_length=64)
    fallback_source: str | None = Field(default=None, max_length=64)
    acquisition_policy_ref: str | None = Field(default=None, max_length=128)
    concurrency: int | None = Field(default=None, ge=1, le=64)
    request_window_hours: float | None = Field(default=None, gt=0, le=24 * 366)


class FieldEvidence(_ProfileModel):
    """一条可复核的证据记录。"""

    field: str = Field(min_length=1, max_length=256)
    provenance: Provenance
    note: str | None = Field(default=None, max_length=1024)
    evidence: str | None = Field(default=None, max_length=1024)
    verified_at: datetime | None = None

    @field_validator("verified_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value)


class Profile(_ProfileModel):
    """可复用的科研配置。"""

    schema_version: Literal["1"] = "1"
    profile_id: Identifier
    name: str = Field(min_length=1, max_length=256)
    version: int = Field(ge=1)
    description: str = Field(default="", max_length=2048)
    dataset: DatasetRef
    variables: list[VariableMapping] = Field(default_factory=list)
    temporal: TemporalPreset = Field(default_factory=TemporalPreset)
    spatial: SpatialPreset = Field(default_factory=SpatialPreset)
    vertical: VerticalPreset = Field(default_factory=VerticalPreset)
    format: FormatPreset = Field(default_factory=FormatPreset)
    acquisition: AcquisitionPreset = Field(default_factory=AcquisitionPreset)
    validation_policy_ref: str | None = Field(default=None, max_length=128)
    provenance: dict[str, Provenance] = Field(default_factory=dict)
    evidence: list[FieldEvidence] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    last_verified_at: datetime | None = None
    verification_status: VerificationStatus = VerificationStatus.DRAFT

    @field_validator("created_at", "updated_at", "last_verified_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value)

    @model_validator(mode="after")
    def _consistency(self) -> Profile:
        names = [variable.name for variable in self.variables]
        if len(set(names)) != len(names):
            raise ValueError("duplicate variable names in profile")
        if (
            self.verification_status is VerificationStatus.VERIFIED
            and self.last_verified_at is None
        ):
            raise ValueError("a VERIFIED profile must set last_verified_at")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not be earlier than created_at")
        return self

    @property
    def variable_mappings(self) -> dict[str, dict[str, str]]:
        """``变量 -> {source_id: 原生名}``（从 ``variables[].source_names`` 派生）。"""
        return {
            variable.name: dict(variable.source_names)
            for variable in self.variables
            if variable.source_names
        }

    def field_provenance(
        self, path: str, *, default: Provenance = Provenance.UNKNOWN
    ) -> Provenance:
        """读取字段来源；未登记时返回 ``default``（调用方必须显式选择 default）。"""
        return self.provenance.get(path, default)
