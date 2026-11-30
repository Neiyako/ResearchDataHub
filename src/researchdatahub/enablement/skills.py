"""规范 Skill 的发现、解析与读取。

单一事实源
----------
仓库根 ``skills/<name>/SKILL.md`` 是**唯一**规范来源；客户端格式（Claude Code /
Codex）由安装脚本从同一份文件复制，不在本模块生成第二份。wheel 通过 hatch
``force-include`` 把该目录打包为 ``researchdatahub/_skills``，因此安装后也能读取。

解析失败不致命
--------------
单个 SKILL.md 的 frontmatter 损坏时，Bootstrap 不应整体失败：记录日志并跳过该项，
让其余能力仍可用。需要严格校验时用 ``scripts/check_skills_frontmatter.py``。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import yaml

__all__ = [
    "SkillRecord",
    "SKILL_LOADING_GUIDE",
    "get_skill",
    "list_skills",
    "skill_names",
    "skills_root",
]

logger = logging.getLogger(__name__)

SKILLS_DIR_ENV: Final[str] = "RDH_SKILLS_DIR"
"""显式覆盖 Skills 目录（CI / 非标准安装布局使用）。"""

_FRONTMATTER_FIELDS: Final[frozenset[str]] = frozenset(
    {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
)
"""Agent Skills 标准 frontmatter 字段；出现其它字段说明文件不可移植。"""

SKILL_LOADING_GUIDE: Final[dict[str, tuple[str, ...]]] = {
    "general": ("rdh-core",),
    "scientific_request": ("rdh-core", "rdh-research-intake"),
    "dataset_identification": ("rdh-dataset-discovery", "data-discovery"),
    "download_execution": ("rdh-data-acquisition", "data-acquisition"),
    "validation": ("rdh-data-validation", "data-validation"),
    "task_handoff": ("rdh-task-handoff",),
    "dbas_registration": ("rdh-dbas-integration",),
}
"""请求类型 → 应加载的 Skill。列表中的名字必须能在 :func:`list_skills` 找到。"""


@dataclass(frozen=True)
class SkillRecord:
    """一个规范 Skill 的元数据与正文。"""

    name: str
    description: str
    version: str
    path: Path
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def triggers(self) -> tuple[str, ...]:
        """触发条件（frontmatter ``metadata.triggers``；缺失时为空）。"""
        raw = self.metadata.get("triggers")
        if isinstance(raw, list):
            return tuple(str(item) for item in raw if str(item).strip())
        return ()

    @property
    def dependencies(self) -> tuple[str, ...]:
        """依赖的其它 Skill（``metadata.requires``）。"""
        raw = self.metadata.get("requires")
        if isinstance(raw, list):
            return tuple(str(item) for item in raw if str(item).strip())
        return ()

    @property
    def required_tools(self) -> tuple[str, ...]:
        """声明的 MCP 工具（``metadata.tools``）；未声明时为空，不猜测。"""
        raw = self.metadata.get("tools")
        if isinstance(raw, list):
            return tuple(str(item) for item in raw if str(item).strip())
        return ()

    def summary(self) -> dict[str, Any]:
        """列表视图（不含正文，避免 Bootstrap 一次返回全部 Skill 内容）。"""
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "triggers": list(self.triggers),
            "dependencies": list(self.dependencies),
            "required_tools": list(self.required_tools),
        }


def skills_root() -> Path | None:
    """解析 Skills 目录：显式环境变量 > 打包资源 > 源码 checkout。"""
    explicit = os.environ.get(SKILLS_DIR_ENV)
    if explicit:
        candidate = Path(explicit).expanduser()
        return candidate if candidate.is_dir() else None
    packaged = Path(__file__).resolve().parent.parent / "_skills"
    if packaged.is_dir():
        return packaged
    repo_root = Path(__file__).resolve().parents[3]
    candidate = repo_root / "skills"
    return candidate if candidate.is_dir() else None


def list_skills() -> tuple[SkillRecord, ...]:
    """读取全部规范 Skill（按名称排序）；损坏项跳过并记录日志。"""
    root = skills_root()
    if root is None:
        logger.warning("skills directory not found; agent skills will be empty")
        return ()
    records: list[SkillRecord] = []
    for skill_file in sorted(root.glob("*/SKILL.md")):
        record = _parse_skill(skill_file)
        if record is not None:
            records.append(record)
    return tuple(sorted(records, key=lambda item: item.name))


def skill_names() -> tuple[str, ...]:
    """全部 Skill 名称（供加载策略与兼容性检查）。"""
    return tuple(record.name for record in list_skills())


def get_skill(name: str) -> SkillRecord:
    """按名称读取一个 Skill。

    Raises
    ------
    KeyError
        名称不存在（调用方负责翻译成 ``not_found``）。
    """
    for record in list_skills():
        if record.name == name:
            return record
    raise KeyError(name)


def _parse_skill(path: Path) -> SkillRecord | None:
    """解析单个 ``SKILL.md``；任何结构问题都返回 ``None``（不抛异常）。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("cannot read skill %s: %s", path, exc)
        return None
    frontmatter, body = _split_frontmatter(text)
    if frontmatter is None:
        logger.warning("skill %s has no valid YAML frontmatter; skipped", path)
        return None
    unknown = sorted(set(frontmatter) - _FRONTMATTER_FIELDS)
    if unknown:
        logger.warning("skill %s uses non-standard frontmatter fields %s", path, unknown)
    name = frontmatter.get("name")
    description = frontmatter.get("description")
    if not isinstance(name, str) or not name.strip() or name.strip() != path.parent.name:
        logger.warning("skill %s has invalid name %r; skipped", path, name)
        return None
    if not isinstance(description, str) or not description.strip():
        logger.warning("skill %s has empty description; skipped", path)
        return None
    metadata = frontmatter.get("metadata")
    metadata_map = dict(metadata) if isinstance(metadata, dict) else {}
    version = metadata_map.get("version")
    return SkillRecord(
        name=name.strip(),
        description=description.strip(),
        version=str(version) if version is not None else "0",
        path=path,
        content=body.strip(),
        metadata=metadata_map,
    )


def _split_frontmatter(text: str) -> tuple[dict[str, Any] | None, str]:
    """拆分 ``---`` frontmatter 与正文；格式不合法返回 ``(None, text)``。"""
    if not text.startswith("---"):
        return None, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None, text
    try:
        loaded = yaml.safe_load(parts[1])
    except yaml.YAMLError:
        return None, text
    if not isinstance(loaded, dict):
        return None, text
    return loaded, parts[2]
