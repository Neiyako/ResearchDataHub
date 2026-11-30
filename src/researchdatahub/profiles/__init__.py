"""Scientific Profile Registry：可复用的数据集、变量、时空与采集配置。

Profile 只描述**科学意图**；执行硬限制属于 ``researchdatahub.policy``。两者通过
``acquisition_policy_ref`` / ``validation_policy_ref`` 关联，而不是把限制写进 Profile。
"""

from __future__ import annotations

from researchdatahub.profiles.models import (
    AcquisitionPreset,
    Bounds,
    DatasetRef,
    FieldEvidence,
    FormatPreset,
    Profile,
    Provenance,
    Region,
    SpatialPreset,
    TemporalPreset,
    VariableMapping,
    VerificationStatus,
    VerticalPreset,
)
from researchdatahub.profiles.store import ProfileIssue, ProfileStore

__all__ = [
    "AcquisitionPreset",
    "Bounds",
    "DatasetRef",
    "FieldEvidence",
    "FormatPreset",
    "Profile",
    "ProfileIssue",
    "ProfileStore",
    "Provenance",
    "Region",
    "SpatialPreset",
    "TemporalPreset",
    "VariableMapping",
    "VerificationStatus",
    "VerticalPreset",
]
