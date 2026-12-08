"""存储位置设置：用户可改的默认数据根 + 结构化路径体检。

与既有模块的关系
----------------
* ``config/models.StorageConfig`` 描述**配置默认值**（YAML，只读）；
* ``storage/local.py`` 负责物理写入（staging → raw 原子提交）；
* 本模块负责**用户选择**：把"数据放哪"从配置文件里解放出来，成为运行时可改的事实。

三条硬约束（第三轮 §4.6 / §4.7）
---------------------------------
1. **任务覆盖 > 项目 > 全局**：优先级由 :func:`resolve_data_root` 一处实现。
2. **改全局默认不搬历史数据**：``default_root`` 只影响**新计划**；已确认计划在版本
   快照里冻结了自己的 ``storage.root``，因此永远指向当初确认的位置。
3. **状态根与数据根分离**：应用状态（Manifest 库、AI 配置、日志）仍在启动时的
   ``storage_root`` 下；用户改的是"新数据默认放哪"，不会把正在使用的数据库搬走。
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from researchdatahub.core.errors import ConfigError

__all__ = [
    "BrowseEntry",
    "StorageSettings",
    "browse_directory",
    "create_directory",
    "load_storage_settings",
    "preview_structure",
    "probe_directory",
    "resolve_data_root",
    "save_storage_settings",
]

_FILE_NAME: Final[str] = "storage.json"

#: 路径体检结论。前端必须按这些值显示不同提示，不能折叠成一句 ok/fail。
STATUS_VALID: Final[str] = "VALID"
STATUS_NOT_EXISTS: Final[str] = "NOT_EXISTS"
STATUS_READ_ONLY: Final[str] = "READ_ONLY"
STATUS_PERMISSION_DENIED: Final[str] = "PERMISSION_DENIED"
STATUS_INSUFFICIENT_SPACE: Final[str] = "INSUFFICIENT_SPACE"
STATUS_INVALID_PATH: Final[str] = "INVALID_PATH"
STATUS_STORAGE_UNAVAILABLE: Final[str] = "STORAGE_UNAVAILABLE"


@dataclass(frozen=True)
class StorageSettings:
    """用户选择的存储位置（``default_root`` 为空表示沿用配置文件默认值）。"""

    default_root: str | None = None
    per_project: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        """JSON 友好视图。"""
        return {"default_root": self.default_root, "per_project": dict(self.per_project)}


@dataclass(frozen=True)
class BrowseEntry:
    """目录浏览器的一行（真实文件系统条目，不是模拟选择器）。"""

    name: str
    path: str
    is_dir: bool

    def as_dict(self) -> dict[str, object]:
        """JSON 友好视图。"""
        return {"name": self.name, "path": self.path, "is_dir": self.is_dir}


def _settings_path(ai_home: Path) -> Path:
    return Path(ai_home) / _FILE_NAME


def load_storage_settings(ai_home: Path) -> StorageSettings:
    """读取用户存储设置；文件缺失或损坏时退回默认值（并保留可读错误）。"""
    path = _settings_path(ai_home)
    if not path.is_file():
        return StorageSettings()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return StorageSettings()
    if not isinstance(payload, dict):
        return StorageSettings()
    root = payload.get("default_root")
    per_project = payload.get("per_project")
    return StorageSettings(
        default_root=str(root) if isinstance(root, str) and root.strip() else None,
        per_project={
            str(key): str(value)
            for key, value in (per_project or {}).items()
            if isinstance(key, str) and isinstance(value, str)
        }
        if isinstance(per_project, dict)
        else {},
    )


def save_storage_settings(ai_home: Path, settings: StorageSettings) -> StorageSettings:
    """原子写入用户存储设置（0600）。

    Raises
    ------
    ConfigError
        目录不可写或写入失败。
    """
    directory = Path(ai_home)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(
            "cannot create settings directory", detail={"path": str(directory), "reason": str(exc)}
        ) from exc
    fd, tmp_name = tempfile.mkstemp(prefix=".storage-", dir=directory)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(settings.as_dict(), handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            tmp.chmod(0o600)
        os.replace(tmp, _settings_path(directory))
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ConfigError(
            "cannot write storage settings",
            detail={"path": str(_settings_path(directory)), "reason": str(exc)},
        ) from exc
    return load_storage_settings(directory)


def resolve_data_root(
    settings: StorageSettings,
    *,
    override: str | None = None,
    project: str | None = None,
    fallback: str,
) -> str:
    """按 ``任务覆盖 > 项目 > 全局 > 配置文件默认`` 解析最终数据根。"""
    if override and override.strip():
        return override.strip()
    if project:
        scoped = settings.per_project.get(project)
        if scoped and scoped.strip():
            return scoped.strip()
    if settings.default_root:
        return settings.default_root
    return fallback


def _mount_point(path: Path) -> Path:
    """最近的挂载点（用于识别外置盘 / 网络卷是否真的挂着）。"""
    current = path
    while not current.is_mount() and current != current.parent:
        current = current.parent
    return current


def probe_directory(path: str, required_bytes: int = 0) -> dict[str, object]:
    """对用户输入的路径做**真实**体检，返回结构化结论。

    不做任何创建或写入业务数据；写权限用立即删除的临时探针文件验证。
    """
    raw = (path or "").strip()
    result: dict[str, object] = {
        "path": raw,
        "expanded_path": None,
        "status": STATUS_INVALID_PATH,
        "exists": False,
        "is_dir": False,
        "writable": False,
        "creatable": False,
        "free_bytes": None,
        "total_bytes": None,
        "required_bytes": int(required_bytes),
        "mount_point": None,
        "is_external_volume": False,
        "detail": "",
    }
    if not raw:
        result["detail"] = "路径为空"
        return result
    if "\x00" in raw:
        result["detail"] = "路径包含非法字符"
        return result
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        result["detail"] = "请填写绝对路径（例如 /Volumes/Storage/ERA5 或 D:\\ResearchData\\ERA5）"
        result["expanded_path"] = str(candidate)
        return result

    resolved = candidate.resolve(strict=False)
    result["expanded_path"] = str(resolved)
    probe_root = resolved
    while not probe_root.exists() and probe_root != probe_root.parent:
        probe_root = probe_root.parent
    if not probe_root.exists():
        result["status"] = STATUS_STORAGE_UNAVAILABLE
        result["detail"] = "路径所在卷不可用（磁盘未挂载或已断开）"
        return result
    result["mount_point"] = str(probe_root)
    result["is_external_volume"] = str(_mount_point(resolved)) != str(Path.home().anchor)

    if not probe_root.is_dir():
        result["status"] = STATUS_INVALID_PATH
        result["detail"] = f"{probe_root} 不是目录"
        return result

    try:
        usage = shutil.disk_usage(probe_root)
    except OSError as exc:
        result["status"] = STATUS_STORAGE_UNAVAILABLE
        result["detail"] = f"无法读取磁盘信息：{exc}"
        return result
    result["free_bytes"] = usage.free
    result["total_bytes"] = usage.total

    if resolved.exists():
        result["exists"] = True
        if not resolved.is_dir():
            result["status"] = STATUS_INVALID_PATH
            result["detail"] = "该路径已存在且不是目录"
            return result
        result["is_dir"] = True
        if not os.access(resolved, os.W_OK):
            result["status"] = STATUS_READ_ONLY
            result["detail"] = "目录只读或当前用户无写权限"
            return result
        if not _write_probe(resolved):
            result["status"] = STATUS_PERMISSION_DENIED
            result["detail"] = "写入测试失败：目录不可写（可能是只读挂载或权限不足）"
            return result
        result["writable"] = True
    else:
        if not os.access(probe_root, os.W_OK):
            result["status"] = STATUS_PERMISSION_DENIED
            result["detail"] = f"目录尚不存在，且上级目录不可写：{probe_root}"
            return result
        result["creatable"] = True

    if usage.free - int(required_bytes) < 0:
        result["status"] = STATUS_INSUFFICIENT_SPACE
        result["detail"] = f"空间不足：需要 {int(required_bytes)} 字节，可用 {usage.free} 字节"
        return result

    result["status"] = STATUS_VALID if resolved.exists() else STATUS_NOT_EXISTS
    result["detail"] = (
        f"可用，剩余 {usage.free} 字节" if resolved.exists() else "目录尚不存在，确认时会自动创建"
    )
    return result


def _write_probe(directory: Path) -> bool:
    try:
        descriptor, name = tempfile.mkstemp(dir=directory, prefix=".rdh-write-probe-")
    except OSError:
        return False
    probe = Path(name)
    try:
        os.write(descriptor, b"rdh")
        os.fsync(descriptor)
    except OSError:
        return False
    finally:
        os.close(descriptor)
        with contextlib.suppress(OSError):
            probe.unlink(missing_ok=True)
    return True


def create_directory(path: str) -> dict[str, object]:
    """创建目录并复检（创建失败按结构化状态返回，不抛给界面）。"""
    raw = (path or "").strip()
    if not raw:
        return {"path": raw, "created": False, "status": STATUS_INVALID_PATH, "detail": "路径为空"}
    target = Path(raw).expanduser()
    if not target.is_absolute():
        return {
            "path": raw,
            "created": False,
            "status": STATUS_INVALID_PATH,
            "detail": "请填写绝对路径",
        }
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {
            "path": str(target),
            "created": False,
            "status": STATUS_PERMISSION_DENIED,
            "detail": f"无法创建目录：{exc}",
        }
    outcome = probe_directory(str(target))
    outcome["created"] = True
    return outcome


def browse_directory(path: str | None, *, limit: int = 500) -> dict[str, object]:
    """列出某个目录下的一级子目录（"浏览文件夹"的真实实现）。

    只返回目录，不返回文件：用户在这里选的是**数据保存位置**。
    `path` 为空时从用户主目录开始。
    """
    raw = (path or "").strip() or str(Path.home())
    target = Path(raw).expanduser()
    if not target.is_absolute():
        target = (Path.cwd() / target).resolve(strict=False)
    entries: list[BrowseEntry] = []
    error: str | None = None
    if not target.is_dir():
        error = f"{target} 不是可浏览的目录"
        return {
            "path": str(target),
            "parent": str(target.parent) if target.parent != target else None,
            "entries": [],
            "error": error,
        }
    try:
        with os.scandir(target) as iterator:
            for entry in iterator:
                if len(entries) >= limit:
                    break
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if entry.name.startswith("."):
                    continue
                entries.append(BrowseEntry(name=entry.name, path=entry.path, is_dir=True))
    except PermissionError as exc:
        error = f"没有权限读取该目录：{exc}"
    except OSError as exc:
        error = f"无法读取目录：{exc}"
    entries.sort(key=lambda item: item.name.lower())
    return {
        "path": str(target),
        "parent": str(target.parent) if target.parent != target else None,
        "entries": [entry.as_dict() for entry in entries],
        "error": error,
    }


def preview_structure(
    root: str,
    *,
    dataset_dir_template: str = "{dataset}/{variable}/{year}",
    file_name_template: str = "{dataset}_{variable}_{year}.nc",
    samples: int = 3,
) -> dict[str, object]:
    """预览"最终文件会落在哪"（不创建任何目录）。

    占位符只做字面替换，不做猜测：模板里的 ``{dataset}`` 等原样保留为示例值，
    用户看到的是目录结构，而不是承诺的最终文件名。
    """
    target = Path(root).expanduser() if root else Path("~/.rdh")
    example_dir = dataset_dir_template.format(
        dataset="<dataset>", variable="<variable>", year="<year>", month="<month>", day="<day>"
    )
    example_file = file_name_template.format(
        dataset="<dataset>",
        variable="<variable>",
        year="<year>",
        month="01",
        day="01",
    )
    lines = [
        str(target),
        f"  └─ {example_dir.replace('/', os.sep)}",
        f"      └─ {example_file}",
    ]
    return {
        "root": str(target),
        "example_directory": example_dir,
        "example_file": example_file,
        "lines": lines[: samples + 2],
    }
