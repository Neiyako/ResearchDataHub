"""跨平台运行时信息与目录约定。

科学处理逻辑不在这里；本模块只回答"当前是什么系统、用户级目录在哪、还剩多少空间"
这类平台问题。所有路径都用 :mod:`pathlib` 表示，不拼 shell 字符串。
"""

from __future__ import annotations

import os
import platform as _stdlib_platform
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = [
    "PlatformInfo",
    "cache_dir",
    "config_dir",
    "current",
    "data_dir",
    "free_bytes",
    "log_dir",
    "nearest_existing",
    "state_root",
    "writable",
]

_WINDOWS: Final[str] = "windows"
_MACOS: Final[str] = "macos"
_LINUX: Final[str] = "linux"
_OTHER: Final[str] = "other"


@dataclass(frozen=True)
class PlatformInfo:
    """当前操作系统与解释器的只读快照。"""

    system: str
    machine: str
    python: str
    implementation: str

    @property
    def is_windows(self) -> bool:
        """是否为 Windows。"""
        return self.system == _WINDOWS

    @property
    def is_macos(self) -> bool:
        """是否为 macOS。"""
        return self.system == _MACOS

    @property
    def is_linux(self) -> bool:
        """是否为 Linux。"""
        return self.system == _LINUX

    @property
    def label(self) -> str:
        """面向用户的一行描述。"""
        return f"{self.system} ({self.machine}) · Python {self.python}"


def current() -> PlatformInfo:
    """识别当前平台（只依据 ``sys.platform``，不解析 shell 字符串）。"""
    if sys.platform == "win32":
        system = _WINDOWS
    elif sys.platform == "darwin":
        system = _MACOS
    elif sys.platform.startswith("linux"):
        system = _LINUX
    else:  # pragma: no cover - 其他 POSIX 平台按通用约定处理
        system = _OTHER
    return PlatformInfo(
        system=system,
        machine=_stdlib_platform.machine() or "unknown",
        python=_stdlib_platform.python_version(),
        implementation=_stdlib_platform.python_implementation(),
    )


def _home() -> Path:
    return Path.home()


def config_dir() -> Path:
    """用户级配置目录（按平台约定；不创建）。"""
    info = current()
    if info.is_windows:
        base = os.environ.get("APPDATA")
        return Path(base) / "RDH" if base else _home() / "AppData" / "Roaming" / "RDH"
    if info.is_macos:
        return _home() / "Library" / "Application Support" / "RDH"
    base = os.environ.get("XDG_CONFIG_HOME")
    return Path(base) / "rdh" if base else _home() / ".config" / "rdh"


def data_dir() -> Path:
    """用户级数据目录（按平台约定；不创建）。"""
    info = current()
    if info.is_windows:
        base = os.environ.get("LOCALAPPDATA")
        return Path(base) / "RDH" if base else _home() / "AppData" / "Local" / "RDH"
    if info.is_macos:
        return _home() / "Library" / "Application Support" / "RDH"
    base = os.environ.get("XDG_DATA_HOME")
    return Path(base) / "rdh" if base else _home() / ".local" / "share" / "rdh"


def cache_dir() -> Path:
    """用户级缓存目录（按平台约定；不创建）。"""
    info = current()
    if info.is_windows:
        return data_dir() / "Cache"
    if info.is_macos:
        return _home() / "Library" / "Caches" / "RDH"
    base = os.environ.get("XDG_CACHE_HOME")
    return Path(base) / "rdh" if base else _home() / ".cache" / "rdh"


def log_dir() -> Path:
    """用户级日志目录（按平台约定；不创建）。"""
    info = current()
    if info.is_windows:
        return data_dir() / "Logs"
    if info.is_macos:
        return _home() / "Library" / "Logs" / "RDH"
    base = os.environ.get("XDG_STATE_HOME")
    return Path(base) / "rdh" / "logs" if base else _home() / ".local" / "state" / "rdh" / "logs"


def state_root() -> Path:
    """RDH 状态根。

    默认沿用 ``~/.rdh``：已有用户的数据、Manifest 与凭据都在这下面，
    不为"平台惯例"而迁移。需要更换时用 ``--root``，或修改配置里的
    ``storage.root``（可写成 ``env:RDH_HOME`` 等引用）。
    """
    return _home() / ".rdh"


def nearest_existing(path: Path) -> Path | None:
    """返回 ``path`` 自身或最近一个已存在的祖先目录；都不存在时返回 ``None``。"""
    candidate = path.expanduser()
    while True:
        if candidate.exists():
            return candidate
        if candidate.parent == candidate:
            return None
        candidate = candidate.parent


def free_bytes(path: Path) -> int:
    """``path`` 所在文件系统的剩余字节数；无法判断时返回 0。"""
    existing = nearest_existing(path)
    if existing is None:
        return 0
    try:
        return int(shutil.disk_usage(existing).free)
    except OSError:  # pragma: no cover - 平台/权限差异
        return 0


def writable(path: Path) -> bool:
    """判断 ``path``（或最近的已存在祖先）是否可写；不做实际写入。"""
    existing = nearest_existing(path)
    if existing is None:
        return False
    return os.access(existing, os.W_OK)
