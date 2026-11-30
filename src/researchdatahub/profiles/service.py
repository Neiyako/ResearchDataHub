"""Profile Registry 的 service 层：搜索、检视、创建、更新、校验与版本。

业务规则（不变量）
------------------
* 创建默认是 ``draft``；不会因为“刚创建”而变成 ``verified``（模型层另有硬校验）。
* 更新必须产生新版本，历史文件保留；并发写入用 ``expected_version`` 检测。
* 搜索只返回**匹配证据**，不会把低分候选说成“确定就是这个 Profile”。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from researchdatahub.config.models import SourcesConfig
from researchdatahub.core.errors import ProfileError
from researchdatahub.profiles.models import Profile, VerificationStatus
from researchdatahub.profiles.store import ProfileStore

__all__ = [
    "STALE_AFTER_DAYS",
    "create_profile",
    "inspect_profile",
    "profile_versions",
    "search_profiles",
    "update_profile",
    "validate_profile",
]

STALE_AFTER_DAYS: int = 180
"""``last_verified_at`` 超过该天数视为过期提示（不自动改状态）。"""


def search_profiles(
    store: ProfileStore,
    *,
    query: str | None = None,
    dataset_id: str | None = None,
    variable: str | None = None,
    region: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """按自由文本与结构化条件搜索（返回每个候选的匹配理由与分数）。"""
    terms = [term for term in (query or "").lower().replace(",", " ").split() if term]
    results: list[dict[str, Any]] = []
    for profile in store.latest():
        score = 0
        reasons: list[str] = []
        if dataset_id is not None and profile.dataset.dataset_id == dataset_id:
            score += 10
            reasons.append("dataset_id exact match")
        if variable is not None and any(item.name == variable for item in profile.variables):
            score += 8
            reasons.append("variable present")
        if region is not None and region in profile.spatial.regions:
            score += 6
            reasons.append("region present")
        haystack = " ".join(
            [
                profile.profile_id,
                profile.name,
                profile.description,
                profile.dataset.dataset_id,
                profile.dataset.name,
                profile.dataset.product_family or "",
                *(item.name for item in profile.variables),
                *(item.long_name or "" for item in profile.variables),
                *profile.spatial.regions,
            ]
        ).lower()
        hits = [term for term in terms if term in haystack]
        score += len(hits)
        reasons.extend(f"text:{term}" for term in hits)
        if score <= 0 and (terms or dataset_id or variable or region):
            continue
        results.append(
            {
                "profile_id": profile.profile_id,
                "version": profile.version,
                "name": profile.name,
                "dataset_id": profile.dataset.dataset_id,
                "verification_status": profile.verification_status.value,
                "score": score,
                "match_reasons": reasons,
            }
        )
    results.sort(key=lambda item: (-item["score"], item["profile_id"]))
    return {"profiles": results[: max(1, limit)], "count": len(results), "query_terms": terms}


def inspect_profile(
    store: ProfileStore, profile_id: str, *, version: int | None = None
) -> dict[str, Any]:
    """返回 Profile 的完整内容与版本历史（不含任何凭据）。"""
    profile = store.get(profile_id, version=version)
    return {
        "profile": profile.model_dump(mode="json"),
        "versions": list(store.versions(profile_id)),
        "selected_version": profile.version,
        "stale": _is_stale(profile),
    }


def create_profile(
    store: ProfileStore, payload: Mapping[str, Any], *, now: datetime | None = None
) -> Profile:
    """创建新 Profile（版本号由 store 决定；默认 ``draft``）。"""
    document = dict(payload)
    moment = _utc_now(now)
    document.setdefault("created_at", moment.isoformat())
    document.setdefault("updated_at", moment.isoformat())
    document["version"] = store.next_version(str(document.get("profile_id", "")))
    document.setdefault("verification_status", VerificationStatus.DRAFT.value)
    try:
        profile = Profile.model_validate(document)
    except ValidationError as exc:
        raise _validation_error(exc) from exc
    store.save(profile)
    return profile


def update_profile(
    store: ProfileStore,
    profile_id: str,
    changes: Mapping[str, Any],
    *,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> Profile:
    """以新版本落库一个顶层字段补丁。

    ``changes`` 是**顶层字段**的补丁（``dataset`` / ``variables`` / ``spatial`` 等
    子对象必须提供完整结构）。这样合并语义明确，不会出现“深合并猜意图”。
    """
    current = store.get(profile_id)
    document = current.model_dump(mode="json")
    for key, value in changes.items():
        if key in {"profile_id", "version", "created_at"}:
            raise ProfileError(
                f"field {key!r} is immutable; create a new profile instead",
                detail={"field": key, "profile_id": profile_id},
            )
        document[key] = value
    document["profile_id"] = profile_id
    document["version"] = store.next_version(profile_id)
    document["updated_at"] = _utc_now(now).isoformat()
    if (
        document.get("verification_status") == VerificationStatus.VERIFIED.value
        and changes.get("last_verified_at") is None
    ):
        # 改过科学字段后旧验证时间不再可信；除非调用方同时给出新的 last_verified_at。
        document["last_verified_at"] = None
        document["verification_status"] = VerificationStatus.VALIDATED.value
    try:
        profile = Profile.model_validate(document)
    except ValidationError as exc:
        raise _validation_error(exc) from exc
    store.save(
        profile,
        expected_version=expected_version if expected_version is not None else current.version,
    )
    return profile


def validate_profile(
    profile: Profile,
    *,
    sources_config: SourcesConfig | None = None,
    policy_ids: set[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """对 Profile 做一致性与可执行性检查。

    返回逐项 ``PASS`` / ``WARN`` / ``FAIL`` / ``UNKNOWN``；``FAIL`` 表示该 Profile
    不应参与自动匹配（例如数据集未在配置中声明）。
    """
    checks: list[dict[str, str]] = []
    checks.append(_check("schema", "PASS", f"profile schema v{profile.schema_version}"))

    if sources_config is not None:
        declared = {
            dataset_id
            for config in sources_config.sources.values()
            for dataset_id in config.datasets
        }
        if profile.dataset.dataset_id in declared:
            checks.append(_check("dataset_declared", "PASS", profile.dataset.dataset_id))
        else:
            checks.append(
                _check(
                    "dataset_declared",
                    "FAIL",
                    f"{profile.dataset.dataset_id!r} is not declared by any configured source",
                )
            )
    else:
        checks.append(_check("dataset_declared", "UNKNOWN", "no sources configuration supplied"))

    missing_units = [item.name for item in profile.variables if not item.units]
    checks.append(
        _check(
            "variable_units",
            "PASS" if not missing_units else "WARN",
            "all variables have units"
            if not missing_units
            else f"missing units: {', '.join(missing_units)}",
        )
    )

    if profile.verification_status is VerificationStatus.VERIFIED and profile.last_verified_at:
        checks.append(
            _check("verified", "PASS", f"verified at {profile.last_verified_at.isoformat()}")
        )
    elif profile.verification_status is VerificationStatus.VERIFIED:
        checks.append(_check("verified", "FAIL", "VERIFIED without last_verified_at"))
    else:
        checks.append(
            _check(
                "verified",
                "WARN",
                f"status={profile.verification_status.value}; treat values as unverified",
            )
        )

    if _is_stale(profile, now=now):
        checks.append(
            _check(
                "freshness",
                "WARN",
                f"last_verified_at older than {STALE_AFTER_DAYS} days or missing",
            )
        )
    else:
        checks.append(_check("freshness", "PASS", "recently verified"))

    if policy_ids is not None:
        refs = [
            ref
            for ref in (profile.acquisition.acquisition_policy_ref, profile.validation_policy_ref)
            if ref
        ]
        missing = [ref for ref in refs if ref not in policy_ids]
        checks.append(
            _check(
                "policy_refs",
                "PASS" if not missing else "WARN",
                "all policy refs resolve" if not missing else f"unknown: {', '.join(missing)}",
            )
        )

    failed = any(item["status"] == "FAIL" for item in checks)
    return {
        "ok": not failed,
        "profile_id": profile.profile_id,
        "version": profile.version,
        "checks": checks,
        "verification_status": profile.verification_status.value,
    }


def profile_versions(store: ProfileStore, profile_id: str) -> dict[str, Any]:
    """版本历史（存在性与各版本时间戳）。"""
    versions = store.versions(profile_id)
    if not versions:
        raise ProfileError(
            f"profile {profile_id!r} does not exist",
            detail={"profile_id": profile_id, "kind": "profile"},
        )
    timeline = []
    for version in versions:
        profile = store.get(profile_id, version=version)
        timeline.append(
            {
                "version": version,
                "updated_at": profile.updated_at.isoformat(),
                "verification_status": profile.verification_status.value,
                "last_verified_at": None
                if profile.last_verified_at is None
                else profile.last_verified_at.isoformat(),
            }
        )
    return {"profile_id": profile_id, "versions": list(versions), "timeline": timeline}


def profile_path(store: ProfileStore, profile_id: str, *, version: int | None = None) -> Path:
    """返回某版本文件的定位路径（用户文件或内置文件）。"""
    profile = store.get(profile_id, version=version)
    user = store.user_dir / f"{profile_id}.v{profile.version}.yaml"
    if user.is_file():
        return user
    return store.builtin_dir / f"{profile_id}.v{profile.version}.yaml"


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"check": name, "status": status, "detail": detail}


def _is_stale(profile: Profile, *, now: datetime | None = None) -> bool:
    if profile.last_verified_at is None:
        return True
    moment = _utc_now(now)
    return moment - profile.last_verified_at > timedelta(days=STALE_AFTER_DAYS)


def _utc_now(now: datetime | None) -> datetime:
    moment = datetime.now(UTC) if now is None else now
    if moment.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return moment.astimezone(UTC)


def _validation_error(exc: ValidationError) -> ProfileError:
    errors = exc.errors()
    first = errors[0] if errors else {"loc": (), "msg": "invalid profile"}
    location = ".".join(str(part) for part in first.get("loc", ()))
    return ProfileError(
        f"profile validation failed at {location}: {first.get('msg', 'invalid')}",
        detail={
            "field": location,
            "errors": [
                {
                    "loc": ".".join(str(part) for part in item.get("loc", ())),
                    "msg": str(item.get("msg", "")),
                }
                for item in errors[:10]
            ],
        },
    )
