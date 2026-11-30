"""把自然语言需求解析成结构化、带 provenance 的研究需求。

原则
----
* **复用已知**：命中 Profile 时直接继承数据集、变量、区域、分辨率与垂直层，不再追问。
* **不猜**：Profile 未覆盖且文本未给出的字段进入 ``missing``，由 Agent 只问必要的部分。
* **冲突显性化**：多个 Profile 同分时不自动择一；用户显式覆盖 Profile 时记录来源与冲突。
* **来源可追溯**：每个继承字段都带 :class:`Provenance`，草稿 Profile 的值必须提示未验证。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from researchdatahub.profiles.models import (
    Profile,
    Provenance,
    Region,
    VerificationStatus,
)
from researchdatahub.profiles.service import STALE_AFTER_DAYS
from researchdatahub.profiles.store import ProfileStore

__all__ = ["match_profiles", "resolve_requirement"]

_MONTHS: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_YEAR = re.compile(r"\b(19\d{2}|20\d{2})\b")
_MONTH_RANGE = re.compile(
    rf"\b({_MONTH_PATTERN})\b\s*(?:to|through|until|[-–—])\s*\b({_MONTH_PATTERN})\b",
    re.IGNORECASE,
)
_MONTH_SINGLE = re.compile(rf"\b({_MONTH_PATTERN})\b", re.IGNORECASE)


def match_profiles(
    store: ProfileStore,
    *,
    text: str | None = None,
    dataset_id: str | None = None,
    variables: Sequence[str] | None = None,
) -> dict[str, Any]:
    """按文本/数据集/变量给候选 Profile 打分；同分时明确报告歧义。"""
    lowered = (text or "").lower()
    tokens = set(re.findall(r"[a-z0-9]+", lowered))
    wanted_variables = {item.lower() for item in (variables or ())}
    scored: list[dict[str, Any]] = []
    for profile in store.latest():
        score = 0
        reasons: list[str] = []
        if dataset_id is not None and profile.dataset.dataset_id == dataset_id:
            score += 20
            reasons.append("dataset_id exact match")
        product = (profile.dataset.product_family or "").lower()
        if product and product in tokens:
            score += 10
            reasons.append(f"product:{product}")
        names = {item.name.lower() for item in profile.variables}
        matched_variables = sorted(names & wanted_variables)
        if matched_variables:
            score += 5 * len(matched_variables)
            reasons.append("variables:" + ",".join(matched_variables))
        if any(name in tokens for name in names):
            score += 3
            reasons.append("variable name in text")
        region_hits = [
            region_id
            for region_id in profile.spatial.regions
            if any(part in tokens for part in region_id.split("_") if len(part) > 2)
        ]
        if region_hits:
            score += 5
            reasons.append("region:" + ",".join(region_hits))
        profile_tokens = set(
            re.findall(
                r"[a-z0-9]+", f"{profile.profile_id} {profile.name} {profile.description}".lower()
            )
        )
        overlap = profile_tokens & tokens
        if overlap:
            score += min(len(overlap), 5)
            reasons.append("text:" + ",".join(sorted(overlap)[:5]))
        if score > 0:
            scored.append(
                {
                    "profile_id": profile.profile_id,
                    "version": profile.version,
                    "name": profile.name,
                    "score": score,
                    "match_reasons": reasons,
                    "verification_status": profile.verification_status.value,
                }
            )
    scored.sort(key=lambda item: (-item["score"], item["profile_id"]))
    tied = len(scored) > 1 and scored[0]["score"] == scored[1]["score"]
    return {
        "candidates": scored,
        "ambiguous": tied,
        "selected": None if tied or not scored else scored[0]["profile_id"],
    }


def resolve_requirement(
    store: ProfileStore,
    *,
    profile_id: str | None = None,
    profile_version: int | None = None,
    text: str | None = None,
    variables: Sequence[str] | None = None,
    overrides: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """把需求解析成结构化结果（不创建计划、不访问远端）。

    ``overrides`` 表示"当前任务的显式指令"，优先级最高；其结构是顶层字段的子集，
    例如 ``{"temporal": {"years": [2010], "months": [5]}}``。
    """
    moment = datetime.now(UTC) if now is None else now
    candidates = match_profiles(store, text=text, variables=variables)
    ambiguity = None
    profile: Profile | None = None
    if profile_id is not None:
        profile = store.get(profile_id, version=profile_version)
    elif candidates["ambiguous"]:
        ambiguity = {
            "reason": "multiple profiles matched with equal score",
            "candidates": candidates["candidates"][:5],
        }
    elif candidates["selected"] is not None:
        profile = store.get(str(candidates["selected"]))

    requirement: dict[str, Any] = {
        "request_id": f"req-{uuid4().hex[:12]}",
        "dataset": None,
        "variables": [],
        "temporal": {"years": [], "months": [], "resolution": None},
        "spatial": {
            "region": None,
            "latitude": None,
            "longitude": None,
            "resolution_degrees": None,
        },
        "vertical": {"kind": "none", "levels": None},
        "format": {"format": None},
        "sources": {"preferred": None, "fallback": None},
    }
    provenance: dict[str, Provenance] = {}
    warnings: list[str] = []
    conflicts: list[dict[str, Any]] = []
    missing: list[dict[str, str]] = []

    if profile is not None:
        requirement["profile"] = {
            "profile_id": profile.profile_id,
            "version": profile.version,
            "verification_status": profile.verification_status.value,
            "last_verified_at": None
            if profile.last_verified_at is None
            else profile.last_verified_at.isoformat(),
        }
        requirement["dataset"] = {
            "dataset_id": profile.dataset.dataset_id,
            "name": profile.dataset.name,
            "product_family": profile.dataset.product_family,
            "dataset_version": profile.dataset.dataset_version,
            "provider": profile.dataset.provider,
        }
        provenance["dataset"] = profile.field_provenance(
            "dataset.dataset_id", default=Provenance.PROJECT_INHERITED
        )
        requirement["variables"] = [
            {
                "name": item.name,
                "units": item.units,
                "long_name": item.long_name,
                "provenance": profile.field_provenance(
                    "variables", default=Provenance.PROJECT_INHERITED
                ),
            }
            for item in profile.variables
        ]
        provenance["variables"] = profile.field_provenance(
            "variables", default=Provenance.PROJECT_INHERITED
        )
        requirement["temporal"]["resolution"] = profile.temporal.resolution
        provenance["temporal.resolution"] = profile.field_provenance(
            "temporal.resolution", default=Provenance.PROJECT_INHERITED
        )
        region_id, region = _select_region(profile, text)
        if region is not None:
            requirement["spatial"] = {
                "region": region_id,
                "latitude": {"min": region.latitude.min, "max": region.latitude.max},
                "longitude": {"min": region.longitude.min, "max": region.longitude.max},
                "resolution_degrees": profile.spatial.resolution_degrees,
            }
            provenance["spatial"] = profile.field_provenance(
                f"spatial.regions.{region_id}", default=Provenance.PROJECT_INHERITED
            )
        requirement["vertical"] = {"kind": profile.vertical.kind, "levels": profile.vertical.levels}
        provenance["vertical"] = profile.field_provenance(
            "vertical.levels", default=Provenance.PROJECT_INHERITED
        )
        requirement["format"] = {"format": profile.format.format}
        provenance["format"] = Provenance.PROJECT_INHERITED
        requirement["sources"] = {
            "preferred": profile.acquisition.preferred_source,
            "fallback": profile.acquisition.fallback_source,
        }
        provenance["sources"] = profile.field_provenance(
            "acquisition.preferred_source", default=Provenance.PROJECT_INHERITED
        )
        if profile.verification_status is not VerificationStatus.VERIFIED:
            warnings.append(
                f"profile {profile.profile_id!r} is {profile.verification_status.value}; "
                "values are reused but not verified against current dataset metadata"
            )
        if (
            profile.last_verified_at is None
            or (moment - profile.last_verified_at).days > STALE_AFTER_DAYS
        ):
            warnings.append("profile has no recent verification timestamp; treat as stale")
        if any(
            entry.field == "variables" and entry.provenance is Provenance.AGENT_PROPOSED
            for entry in profile.evidence
        ):
            warnings.append("variable list is AGENT_PROPOSED; confirm against dataset metadata")
    else:
        missing.append(
            {
                "field": "profile",
                "reason": (
                    "no applicable profile matched; provide profile_id or "
                    "explicit dataset/variables"
                ),
            }
        )

    _apply_text(requirement, provenance, text)
    _apply_overrides(requirement, provenance, overrides, conflicts)
    _collect_missing(requirement, missing)
    if ambiguity is not None:
        conflicts.append({"kind": "ambiguous_profile", **ambiguity})

    return {
        "ok": not conflicts,
        "status": "resolved" if not missing else "needs_input",
        "requirement": requirement,
        "provenance": {key: value.value for key, value in provenance.items()},
        "missing": missing,
        "conflicts": conflicts,
        "warnings": warnings,
        "profile_match": candidates,
    }


def _select_region(profile: Profile, text: str | None) -> tuple[str | None, Region | None]:
    if not profile.spatial.regions:
        return None, None
    lowered = (text or "").lower()
    tokens = set(re.findall(r"[a-z0-9]+", lowered))
    scored: list[tuple[int, str, Region]] = []
    for region_id, region in profile.spatial.regions.items():
        parts = [part for part in region_id.split("_") if len(part) > 2]
        score = sum(1 for part in parts if part in tokens)
        scored.append((score, region_id, region))
    scored.sort(key=lambda item: (-item[0], item[1]))
    if scored[0][0] == 0 and len(scored) > 1:
        return None, None
    return scored[0][1], scored[0][2]


def _apply_text(
    requirement: dict[str, Any], provenance: dict[str, Provenance], text: str | None
) -> None:
    """从文本抽取年份与月份区间（只抽取，不推断具体日期）。"""
    if not text:
        return
    years = sorted({int(match) for match in _YEAR.findall(text)})
    if years:
        requirement["temporal"]["years"] = years
        provenance["temporal.years"] = Provenance.USER_CONFIRMED
    months: list[int] = []
    for start, end in _MONTH_RANGE.findall(text):
        first, last = _MONTHS[start.lower()], _MONTHS[end.lower()]
        if first <= last:
            months.extend(range(first, last + 1))
        else:
            months.extend(list(range(first, 13)) + list(range(1, last + 1)))
    if not months:
        months = sorted({_MONTHS[match.lower()] for match in _MONTH_SINGLE.findall(text)})
    if months:
        requirement["temporal"]["months"] = sorted(set(months))
        provenance["temporal.months"] = Provenance.USER_CONFIRMED


def _apply_overrides(
    requirement: dict[str, Any],
    provenance: dict[str, Provenance],
    overrides: Mapping[str, Any] | None,
    conflicts: list[dict[str, Any]],
) -> None:
    """应用当前任务的显式指令（优先级最高），并记录与 Profile 的冲突。"""
    if not overrides:
        return
    for section, values in overrides.items():
        if section not in requirement:
            conflicts.append({"kind": "unknown_override", "section": section})
            continue
        if not isinstance(values, Mapping):
            conflicts.append({"kind": "invalid_override", "section": section})
            continue
        if section == "variables":
            raw = values.get("names")
            if isinstance(raw, list) and raw:
                requirement["variables"] = [
                    {
                        "name": str(name),
                        "units": None,
                        "provenance": Provenance.USER_CONFIRMED.value,
                    }
                    for name in raw
                ]
                provenance["variables"] = Provenance.USER_CONFIRMED
            continue
        current = requirement.get(section)
        if isinstance(current, dict):
            current.update(dict(values))
        else:
            requirement[section] = dict(values)
        provenance[section] = Provenance.USER_CONFIRMED


def _collect_missing(requirement: dict[str, Any], missing: list[dict[str, str]]) -> None:
    dataset = requirement.get("dataset")
    if not dataset:
        missing.append({"field": "dataset", "reason": "dataset is not resolved"})
    elif dataset.get("dataset_version") in (None, "", "unknown"):
        missing.append(
            {
                "field": "dataset.dataset_version",
                "reason": "product version is unknown; confirm before reproducibility claims",
            }
        )
    temporal = requirement["temporal"]
    if not temporal["years"]:
        missing.append({"field": "temporal.years", "reason": "target years were not provided"})
    if not temporal["months"]:
        missing.append({"field": "temporal.months", "reason": "target months were not provided"})
    if (
        requirement["spatial"].get("region") is None
        and requirement["spatial"].get("latitude") is None
    ):
        missing.append({"field": "spatial", "reason": "region or bounding box was not resolved"})
    if not requirement["variables"]:
        missing.append({"field": "variables", "reason": "no variables were resolved"})
    missing.append(
        {
            "field": "output.path",
            "reason": "delivery destination is task-specific and not stored in profiles",
        }
    )
