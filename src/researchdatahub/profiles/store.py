"""Profile 的文件后端：内置 Profile + 用户 Profile。

存储布局
--------
``<storage_root>/profiles/<profile_id>.v<version>.yaml``
    用户创建/更新的 Profile；每个版本一个文件，更新写新版本而不是覆盖历史。

``researchdatahub/profiles/builtin/*.yaml``
    随包发布的内置 Profile（只读）。同 ``(profile_id, version)`` 时用户文件优先，
    因此用户可以用同版本覆盖内置值做本地校准，而不修改包内容。

损坏文件不会让整个注册表不可用：读取时收集 issue 并在列表中跳过，调用方据此告警。
"""

from __future__ import annotations

import logging
import os
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import ValidationError

from researchdatahub.core.errors import ProfileError
from researchdatahub.profiles.models import Profile

__all__ = ["ProfileIssue", "ProfileStore", "builtin_profile_dir"]

logger = logging.getLogger(__name__)


def builtin_profile_dir() -> Path:
    """包内内置 Profile 目录。"""
    return Path(__file__).resolve().parent / "builtin"


@dataclass(frozen=True)
class ProfileIssue:
    """一个无法加载的 Profile 文件（不阻断其余记录）。"""

    path: Path
    reason: str

    def as_dict(self) -> dict[str, str]:
        """JSON 友好表示。"""
        return {"path": str(self.path), "reason": self.reason}


@dataclass(frozen=True)
class _Located:
    profile: Profile
    path: Path


class ProfileStore:
    """按 ``(profile_id, version)`` 管理 Profile 文件。"""

    def __init__(self, storage_root: Path, *, builtin_dir: Path | None = None) -> None:
        self._user_dir = Path(storage_root).expanduser() / "profiles"
        self._builtin_dir = builtin_dir if builtin_dir is not None else builtin_profile_dir()

    @property
    def user_dir(self) -> Path:
        """用户 Profile 目录（可能尚不存在）。"""
        return self._user_dir

    @property
    def builtin_dir(self) -> Path:
        """内置 Profile 目录。"""
        return self._builtin_dir

    # -- 读取 -------------------------------------------------------------- #
    def load_all(self) -> tuple[tuple[Profile, ...], tuple[ProfileIssue, ...]]:
        """加载全部 Profile；返回 ``(profiles, issues)``，同键时用户文件优先。"""
        located: dict[tuple[str, int], _Located] = {}
        issues: list[ProfileIssue] = []
        for entry in self._scan(self._builtin_dir):
            if isinstance(entry, ProfileIssue):
                issues.append(entry)
                continue
            located.setdefault((entry.profile.profile_id, entry.profile.version), entry)
        for entry in self._scan(self._user_dir):
            if isinstance(entry, ProfileIssue):
                issues.append(entry)
                continue
            located[(entry.profile.profile_id, entry.profile.version)] = entry
        profiles = tuple(
            sorted(
                (item.profile for item in located.values()),
                key=lambda profile: (profile.profile_id, profile.version),
            )
        )
        return profiles, tuple(issues)

    def list_profiles(self) -> tuple[Profile, ...]:
        """全部 Profile（每个 ``profile_id`` 可能有多个版本，按 id/version 排序）。"""
        profiles, issues = self.load_all()
        for issue in issues:
            logger.warning("skipping profile %s: %s", issue.path, issue.reason)
        return profiles

    def latest(self) -> tuple[Profile, ...]:
        """每个 ``profile_id`` 的最高版本。"""
        chosen: dict[str, Profile] = {}
        for profile in self.list_profiles():
            current = chosen.get(profile.profile_id)
            if current is None or profile.version > current.version:
                chosen[profile.profile_id] = profile
        return tuple(sorted(chosen.values(), key=lambda profile: profile.profile_id))

    def get(self, profile_id: str, *, version: int | None = None) -> Profile:
        """读取指定 Profile（缺省取最高版本）。

        Raises
        ------
        ProfileError
            不存在，或同版本同时存在于用户与内置目录且内容不同（不会静默择一）。
        """
        matches = [item for item in self.list_profiles() if item.profile_id == profile_id]
        if not matches:
            raise ProfileError(
                f"profile {profile_id!r} does not exist",
                detail={"profile_id": profile_id, "kind": "profile"},
            )
        if version is None:
            return max(matches, key=lambda item: item.version)
        exact = [item for item in matches if item.version == version]
        if not exact:
            raise ProfileError(
                f"profile {profile_id!r} version {version} does not exist",
                detail={
                    "profile_id": profile_id,
                    "version": version,
                    "available_versions": sorted(item.version for item in matches),
                },
            )
        return exact[0]

    def versions(self, profile_id: str) -> tuple[int, ...]:
        """某 Profile 的全部版本（升序）。"""
        return tuple(
            sorted(item.version for item in self.list_profiles() if item.profile_id == profile_id)
        )

    def next_version(self, profile_id: str) -> int:
        """下一个要写入的版本号。"""
        versions = self.versions(profile_id)
        return 1 if not versions else versions[-1] + 1

    # -- 写入 -------------------------------------------------------------- #
    def save(self, profile: Profile, *, expected_version: int | None = None) -> Path:
        """原子写入一个 Profile 版本文件。

        Parameters
        ----------
        expected_version:
            更新时传入"当前最新版本"。若磁盘上已出现更高版本（并发写入），拒绝覆盖。

        Raises
        ------
        ProfileError
            目标版本已存在、并发版本冲突或写入失败。
        """
        if expected_version is not None:
            current = self.versions(profile.profile_id)
            latest = None if not current else current[-1]
            if latest != expected_version:
                raise ProfileError(
                    f"profile {profile.profile_id!r} changed concurrently",
                    detail={
                        "profile_id": profile.profile_id,
                        "expected_version": expected_version,
                        "latest_version": latest,
                    },
                )
        self._user_dir.mkdir(parents=True, exist_ok=True)
        target = self._user_dir / f"{profile.profile_id}.v{profile.version}.yaml"
        if target.exists():
            raise ProfileError(
                f"profile {profile.profile_id!r} version {profile.version} already exists",
                detail={
                    "profile_id": profile.profile_id,
                    "version": profile.version,
                    "path": str(target),
                },
            )
        payload = profile.model_dump(mode="json")
        text = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
        _atomic_write(target, text)
        return target

    # -- 内部 -------------------------------------------------------------- #
    def _scan(self, directory: Path) -> list[_Located | ProfileIssue]:
        if not directory.is_dir():
            return []
        entries: list[_Located | ProfileIssue] = []
        for path in sorted(directory.glob("*.yaml")):
            try:
                text = path.read_text(encoding="utf-8")
                raw = yaml.safe_load(text)
                if not isinstance(raw, dict):
                    raise ValueError("profile file must contain a YAML mapping")
                profile = Profile.model_validate(raw)
            except (OSError, yaml.YAMLError, ValidationError, ValueError) as exc:
                entries.append(ProfileIssue(path=path, reason=_reason(exc)))
                continue
            entries.append(_Located(profile=profile, path=path))
        return entries


def _reason(exc: Exception) -> str:
    """把异常压缩成稳定的短原因（不泄漏文件内容）。"""
    if isinstance(exc, ValidationError):
        errors = exc.errors()
        if errors:
            location = ".".join(str(part) for part in errors[0].get("loc", ()))
            return f"validation failed at {location}: {errors[0].get('msg', 'invalid')}"
        return "validation failed"
    return f"{type(exc).__name__}: {exc}"[:300]


def _atomic_write(target: Path, text: str) -> None:
    """同目录临时文件 + ``os.replace``，避免半截 Profile 被读到。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except OSError as exc:
        with suppress(OSError):
            os.unlink(temporary)
        raise ProfileError(
            f"cannot write profile to {target}: {exc}",
            detail={"path": str(target)},
        ) from exc
