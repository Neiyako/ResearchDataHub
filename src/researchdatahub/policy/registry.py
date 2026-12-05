"""Policy Registry：内置策略 + 用户覆盖 + 版本指纹。

加载规则
--------
* 内置策略随包发布（``researchdatahub/policy/builtin/*.yaml``）；
* 用户策略放在 ``<storage_root>/policies/*.yaml``，同 ``policy_id`` 时**用户优先**；
* 同一 ``policy_id`` 只保留最高版本（用户同版本覆盖内置，用于本地校准）；
* 损坏文件记为 issue 并跳过，不阻断其余策略。

``registry_version`` 是全部有效策略内容的 sha256 指纹，写入审计与错误信封，
使"这次是按哪一版规则拒绝的"可复核。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from researchdatahub.policy.models import Policy, PolicyStatus

__all__ = ["PolicyIssue", "PolicyRegistry", "builtin_policy_dir", "load_registry"]

logger = logging.getLogger(__name__)


def builtin_policy_dir() -> Path:
    """包内内置策略目录。"""
    return Path(__file__).resolve().parent / "builtin"


@dataclass(frozen=True)
class PolicyIssue:
    """一个无法加载的策略文件。"""

    path: Path
    reason: str

    def as_dict(self) -> dict[str, str]:
        """JSON 友好表示。"""
        return {"path": str(self.path), "reason": self.reason}


@dataclass(frozen=True)
class _Located:
    policy: Policy
    path: Path


class PolicyRegistry:
    """一组已加载的策略（不可变快照）。"""

    def __init__(self, policies: tuple[Policy, ...], issues: tuple[PolicyIssue, ...]) -> None:
        self._policies = tuple(sorted(policies, key=lambda item: (item.policy_id, item.version)))
        self._issues = issues
        self._version = _fingerprint(self._policies)

    @property
    def policies(self) -> tuple[Policy, ...]:
        """全部有效策略（按 id/version 排序）。"""
        return self._policies

    @property
    def issues(self) -> tuple[PolicyIssue, ...]:
        """加载时被跳过的文件。"""
        return self._issues

    @property
    def version(self) -> str:
        """内容指纹（sha256 前 16 位）。"""
        return self._version

    def get(self, policy_id: str, *, version: int | None = None) -> Policy:
        """按 id 读取（缺省取最高版本）。

        Raises
        ------
        KeyError
            策略不存在。
        """
        matches = [item for item in self._policies if item.policy_id == policy_id]
        if not matches:
            raise KeyError(policy_id)
        if version is None:
            return max(matches, key=lambda item: item.version)
        for item in matches:
            if item.version == version:
                return item
        raise KeyError(f"{policy_id}@v{version}")

    def policy_ids(self) -> set[str]:
        """全部策略 ID（Profile 的 policy_ref 校验用）。"""
        return {item.policy_id for item in self._policies}

    def applicable(
        self,
        *,
        source: str | None = None,
        dataset: str | None = None,
        dataset_version: str | None = None,
        project: str | None = None,
        storage_target: str | None = None,
        task_type: str | None = None,
        now: datetime | None = None,
    ) -> tuple[Policy, ...]:
        """返回适用于目标且在 ``now`` 生效的策略，按具体程度降序。"""
        moment = datetime.now(UTC) if now is None else now
        matched = [
            item
            for item in self._policies
            if item.active_at(moment)
            and item.matches(
                source=source,
                dataset=dataset,
                dataset_version=dataset_version,
                project=project,
                storage_target=storage_target,
                task_type=task_type,
            )
        ]
        matched.sort(key=lambda item: (-item.specificity, -item.version, item.policy_id))
        return tuple(matched)

    def describe(self) -> dict[str, Any]:
        """Bootstrap / API 用的紧凑摘要。"""
        return {
            "registry_version": self._version,
            "policy_count": len(self._policies),
            "policy_ids": [item.policy_id for item in self._policies],
            "issues": [issue.as_dict() for issue in self._issues],
        }


def load_registry(storage_root: Path, *, builtin_dir: Path | None = None) -> PolicyRegistry:
    """加载内置与用户策略。

    Parameters
    ----------
    storage_root:
        状态根；用户策略位于 ``<root>/policies``。
    builtin_dir:
        覆盖内置目录（测试用）。
    """
    builtin = builtin_dir if builtin_dir is not None else builtin_policy_dir()
    user = Path(storage_root).expanduser() / "policies"
    located: dict[str, _Located] = {}
    issues: list[PolicyIssue] = []
    for entry in _scan(builtin):
        if isinstance(entry, PolicyIssue):
            issues.append(entry)
            continue
        located.setdefault(entry.policy.policy_id, entry)
    for entry in _scan(user):
        if isinstance(entry, PolicyIssue):
            issues.append(entry)
            continue
        current = located.get(entry.policy.policy_id)
        if current is None or entry.policy.version >= current.policy.version:
            located[entry.policy.policy_id] = entry
    policies = tuple(item.policy for item in located.values())
    for issue in issues:
        logger.warning("skipping policy %s: %s", issue.path, issue.reason)
    return PolicyRegistry(policies, tuple(issues))


def _scan(directory: Path) -> list[_Located | PolicyIssue]:
    if not directory.is_dir():
        return []
    entries: list[_Located | PolicyIssue] = []
    for path in sorted(directory.glob("*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("policy file must contain a YAML mapping")
            policy = Policy.model_validate(raw)
        except (OSError, yaml.YAMLError, ValidationError, ValueError) as exc:
            entries.append(PolicyIssue(path=path, reason=_reason(exc)))
            continue
        if policy.status is PolicyStatus.EXPIRED:
            continue
        entries.append(_Located(policy=policy, path=path))
    return entries


def _reason(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        errors = exc.errors()
        if errors:
            location = ".".join(str(part) for part in errors[0].get("loc", ()))
            return f"validation failed at {location}: {errors[0].get('msg', 'invalid')}"
        return "validation failed"
    return f"{type(exc).__name__}: {exc}"[:300]


def _fingerprint(policies: tuple[Policy, ...]) -> str:
    payload = [
        {
            "policy_id": item.policy_id,
            "version": item.version,
            "scope": item.scope.value,
            "source": item.source,
            "dataset": item.dataset,
            "dataset_version": item.dataset_version,
            "hard": item.hard.non_empty(),
            "soft": item.soft.non_empty(),
        }
        for item in policies
    ]
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]
