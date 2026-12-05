"""Policy Registry 的数据模型。

硬约束与软建议分开放
--------------------
``hard`` 中的约束**阻止**确认/提交；``soft`` 只产生建议，允许用户知情后覆盖。
两者共用同一组字段名，避免出现"同名限制在 A 处是硬、在 B 处是软"的歧义。

约束必须可执行
--------------
每个约束都对应 :mod:`researchdatahub.policy.engine` 中真实的判断；没有执行代码的
经验值（例如声明但未实现的限流）放在 ``soft.declared_rate_limit_per_minute`` 并在
输出中标记 ``enforced: false``，不伪装成硬限制。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from researchdatahub.core.models import Identifier, _utc

__all__ = [
    "ConstraintSet",
    "Policy",
    "PolicyEvidence",
    "PolicyScope",
    "PolicyStatus",
]


class PolicyScope(StrEnum):
    """策略适用范围。越具体的 scope 在合并时越优先。"""

    GLOBAL = "global"
    SOURCE = "source"
    DATASET = "dataset"
    DATASET_VERSION = "dataset_version"
    PROJECT = "project"
    STORAGE_TARGET = "storage_target"
    TASK_TYPE = "task_type"


class PolicyStatus(StrEnum):
    """策略生命周期。``expired`` 由 ``expires_at`` 计算，也可显式停用。"""

    ACTIVE = "active"
    DRAFT = "draft"
    DISABLED = "disabled"
    EXPIRED = "expired"


class _PolicyModel(BaseModel):
    """策略模型的公共配置。"""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        str_strip_whitespace=True,
        validate_default=True,
        use_enum_values=False,
    )


class PolicyEvidence(_PolicyModel):
    """一条策略证据：观察到了什么、在哪验证、何时。"""

    note: str = Field(min_length=1, max_length=1024)
    source: str = Field(default="observed", max_length=256)
    observed_at: datetime | None = None
    verified: bool = False

    @field_validator("observed_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value)


class ConstraintSet(_PolicyModel):
    """一组可执行约束；``None`` 表示该策略不对此字段表态。"""

    max_concurrency: int | None = Field(default=None, ge=1, le=64)
    max_request_window_hours: float | None = Field(default=None, gt=0, le=24 * 366)
    max_fields_per_request: int | None = Field(default=None, ge=1)
    max_tasks_per_plan: int | None = Field(default=None, ge=1, le=1_000_000)
    max_active_tasks_per_source: int | None = Field(default=None, ge=1, le=10_000)
    probe_size_allowed: bool | None = None
    probe_head_allowed: bool | None = None
    preferred_source: str | None = Field(default=None, max_length=64)
    recommended_concurrency: int | None = Field(default=None, ge=1, le=64)
    declared_rate_limit_per_minute: int | None = Field(default=None, ge=1)

    def merge(self, other: ConstraintSet) -> ConstraintSet:
        """合并两项约束：数值取更严格者，布尔取更保守者，缺失不覆盖。"""
        merged: dict[str, Any] = {}
        for name in type(self).model_fields:
            left = getattr(self, name)
            right = getattr(other, name)
            if left is None:
                merged[name] = right
            elif right is None:
                merged[name] = left
            elif isinstance(left, bool):
                merged[name] = left and right
            elif isinstance(left, int | float):
                merged[name] = min(left, right)
            else:
                merged[name] = left
        return ConstraintSet.model_validate(merged)

    def non_empty(self) -> dict[str, Any]:
        """只返回显式设置的约束（供 API 展示，不输出一堆 null）。"""
        return {
            name: getattr(self, name)
            for name in type(self).model_fields
            if getattr(self, name) is not None
        }


class Policy(_PolicyModel):
    """一条版本化策略。"""

    schema_version: Literal["1"] = "1"
    policy_id: Identifier
    version: int = Field(ge=1)
    title: str = Field(default="", max_length=256)
    scope: PolicyScope
    source: str | None = Field(default=None, max_length=64)
    dataset: str | None = Field(default=None, max_length=128)
    dataset_version: str | None = Field(default=None, max_length=64)
    project: str | None = Field(default=None, max_length=64)
    storage_target: str | None = Field(default=None, max_length=128)
    task_type: str | None = Field(default=None, max_length=64)
    conditions: dict[str, str] = Field(default_factory=dict)
    hard: ConstraintSet = Field(default_factory=ConstraintSet)
    soft: ConstraintSet = Field(default_factory=ConstraintSet)
    evidence: list[PolicyEvidence] = Field(default_factory=list)
    notes: str | None = Field(default=None, max_length=2048)
    effective_at: datetime | None = None
    expires_at: datetime | None = None
    last_verified_at: datetime | None = None
    status: PolicyStatus = PolicyStatus.ACTIVE

    @field_validator("effective_at", "expires_at", "last_verified_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value)

    @model_validator(mode="after")
    def _consistency(self) -> Policy:
        if (
            self.effective_at is not None
            and self.expires_at is not None
            and self.expires_at <= self.effective_at
        ):
            raise ValueError("expires_at must be later than effective_at")
        target_field = {
            PolicyScope.SOURCE: self.source,
            PolicyScope.DATASET: self.dataset,
            PolicyScope.DATASET_VERSION: self.dataset,
            PolicyScope.PROJECT: self.project,
            PolicyScope.STORAGE_TARGET: self.storage_target,
            PolicyScope.TASK_TYPE: self.task_type,
        }.get(self.scope)
        if self.scope is not PolicyScope.GLOBAL and not target_field:
            raise ValueError(f"scope {self.scope.value!r} requires its target field")
        if self.status is PolicyStatus.ACTIVE and not self.evidence:
            raise ValueError("an ACTIVE policy must carry at least one evidence entry")
        if self.scope is PolicyScope.DATASET_VERSION and not self.dataset_version:
            raise ValueError("dataset_version scope requires dataset_version")
        return self

    @property
    def specificity(self) -> int:
        """Scope 的具体程度（越大越优先）。"""
        order = {
            PolicyScope.GLOBAL: 0,
            PolicyScope.SOURCE: 1,
            PolicyScope.DATASET: 2,
            PolicyScope.DATASET_VERSION: 3,
            PolicyScope.PROJECT: 2,
            PolicyScope.STORAGE_TARGET: 2,
            PolicyScope.TASK_TYPE: 1,
        }
        return order[self.scope]

    def matches(
        self,
        *,
        source: str | None = None,
        dataset: str | None = None,
        dataset_version: str | None = None,
        project: str | None = None,
        storage_target: str | None = None,
        task_type: str | None = None,
    ) -> bool:
        """判断策略是否适用于目标（未提供的维度不参与过滤）。"""
        if self.scope is PolicyScope.GLOBAL:
            return True
        checks = [
            (self.source, source),
            (self.dataset, dataset),
            (self.dataset_version, dataset_version),
            (self.project, project),
            (self.storage_target, storage_target),
            (self.task_type, task_type),
        ]
        return all(expected is None or expected == actual for expected, actual in checks)

    def active_at(self, moment: datetime) -> bool:
        """在给定时刻是否生效（状态 + 生效/过期时间）。"""
        if self.status is not PolicyStatus.ACTIVE:
            return False
        if self.effective_at is not None and moment < self.effective_at:
            return False
        return not (self.expires_at is not None and moment >= self.expires_at)
