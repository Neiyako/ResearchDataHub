"""跨平台磁盘/挂载卷发现：给"安装程序式"存储目标选择器提供真实数据。

原则
----
* **用平台 API，不扫目录猜磁盘**：macOS 走 ``diskutil info -plist`` + ``statvfs``，
  Windows 走 ``GetLogicalDrives`` / ``GetDiskFreeSpaceExW``，Linux 读 ``/proc/mounts``
  并用 ``statvfs`` 校验。任何平台 API 失败都降级为"只报告能确认的字段"，不编造容量。
* **容量只报实测值**：``total/used/free`` 全部来自文件系统；查询失败时为 ``None``，
  前端显示"不可用"，不显示 0。
* **目录浏览有边界**：只能浏览所选磁盘挂载点内部；``resolve()`` 之后必须仍在挂载点内，
  符号链接逃逸会被拒绝。

磁盘状态
--------
``ONLINE`` / ``READ_ONLY`` / ``PERMISSION_DENIED`` / ``UNAVAILABLE`` / ``UNMOUNTED``。
"磁盘任务中途断开"由下载引擎的写入失败与预检余量检查处理（任务进入 RETRY_WAIT /
FAILED，不会静默写到系统盘），本模块只负责如实报告当前状态。
"""

from __future__ import annotations

import hashlib
import logging
import os
import plistlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from researchdatahub.storage.settings import (
    browse_directory,
    create_directory,
    probe_directory,
)

__all__ = [
    "DiskInfo",
    "browse_disk",
    "create_disk_directory",
    "disk_from_id",
    "list_disks",
    "probe_disk",
]

_LOG = logging.getLogger(__name__)

STATUS_ONLINE = "ONLINE"
STATUS_READ_ONLY = "READ_ONLY"
STATUS_PERMISSION_DENIED = "PERMISSION_DENIED"
STATUS_UNAVAILABLE = "UNAVAILABLE"
STATUS_UNMOUNTED = "UNMOUNTED"

_KIND_SYSTEM = "system"
_KIND_EXTERNAL = "external"
_KIND_REMOVABLE = "removable"
_KIND_NETWORK = "network"
_KIND_UNKNOWN = "unknown"

_NETWORK_FILESYSTEMS = {"nfs", "nfs4", "smbfs", "afpfs", "cifs", "webdav", "ftp"}
_PSEUDO_FILESYSTEMS = {
    "proc",
    "sysfs",
    "devtmpfs",
    "devpts",
    "tmpfs",
    "cgroup",
    "cgroup2",
    "pstore",
    "securityfs",
    "debugfs",
    "tracefs",
    "mqueue",
    "hugetlbfs",
    "configfs",
    "fusectl",
    "binfmt_misc",
    "autofs",
    "overlay",
    "squashfs",
    "nsfs",
    "rpc_pipefs",
}


@dataclass(frozen=True)
class DiskInfo:
    """一个可用挂载卷的真实快照。"""

    disk_id: str
    name: str
    label: str
    mount_point: str
    total_bytes: int | None
    used_bytes: int | None
    free_bytes: int | None
    filesystem: str
    kind: str
    writable: bool
    status: str
    is_system: bool
    external: bool
    removable: bool
    suggested_path: str

    @property
    def used_ratio(self) -> float | None:
        """已用比例；容量未知时返回 ``None``。"""
        if not self.total_bytes or self.used_bytes is None:
            return None
        return min(max(self.used_bytes / self.total_bytes, 0.0), 1.0)

    def as_dict(self) -> dict[str, Any]:
        """JSON 友好视图。"""
        return {
            "disk_id": self.disk_id,
            "name": self.name,
            "label": self.label,
            "mount_point": self.mount_point,
            "total_bytes": self.total_bytes,
            "used_bytes": self.used_bytes,
            "free_bytes": self.free_bytes,
            "used_ratio": self.used_ratio,
            "filesystem": self.filesystem,
            "kind": self.kind,
            "writable": self.writable,
            "status": self.status,
            "is_system": self.is_system,
            "external": self.external,
            "removable": self.removable,
            "suggested_path": self.suggested_path,
        }


def list_disks(*, include_network: bool = False) -> list[DiskInfo]:
    """列出当前挂载的磁盘/卷（系统盘优先，其余按可用空间降序）。"""
    try:
        if sys.platform == "darwin":
            disks = _macos_disks()
        elif os.name == "nt":  # pragma: no cover - 在 macOS 上无法执行
            disks = _windows_disks()
        else:
            disks = _linux_disks()
    except Exception:
        _LOG.warning("disk enumeration failed on platform %s", sys.platform, exc_info=True)
        disks = []
    if not include_network:
        disks = [disk for disk in disks if disk.kind != _KIND_NETWORK]
    disks.sort(
        key=lambda disk: (
            not disk.is_system,
            disk.kind != _KIND_EXTERNAL,
            -(disk.free_bytes or 0),
            disk.mount_point,
        )
    )
    return disks


def disk_from_id(disk_id: str) -> DiskInfo | None:
    """按稳定 ID 查找磁盘；未挂载/已拔出时返回 ``None``（不猜测替代磁盘）。"""
    for disk in list_disks(include_network=True):
        if disk.disk_id == disk_id:
            return disk
    return None


def probe_disk(disk_id: str, *, required_bytes: int = 0) -> dict[str, Any]:
    """探测磁盘当前可写性与剩余空间；失败返回结构化状态而不是抛异常。"""
    disk = disk_from_id(disk_id)
    if disk is None:
        return {
            "disk_id": disk_id,
            "status": STATUS_UNAVAILABLE,
            "path": None,
            "free_bytes": None,
            "detail": "磁盘未挂载或已断开；不会自动切换到其它磁盘",
        }
    result = probe_directory(disk.mount_point, required_bytes=required_bytes)
    return {"disk_id": disk_id, "mount_point": disk.mount_point, **result}


def browse_disk(disk_id: str, path: str | None = None, *, limit: int = 500) -> dict[str, Any]:
    """浏览磁盘内目录；路径越界（``..`` / 符号链接逃逸）一律拒绝。"""
    disk = disk_from_id(disk_id)
    if disk is None:
        return {
            "disk_id": disk_id,
            "path": None,
            "entries": [],
            "error": "磁盘未挂载或已断开",
            "status": STATUS_UNAVAILABLE,
        }
    mount = Path(disk.mount_point)
    target = Path(path).expanduser() if path else mount
    try:
        resolved_mount = mount.resolve(strict=False)
        resolved_target = target.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        return {
            "disk_id": disk_id,
            "path": str(target),
            "entries": [],
            "error": f"路径无法解析: {exc}",
            "status": "INVALID_PATH",
        }
    if not _within(resolved_target, resolved_mount):
        return {
            "disk_id": disk_id,
            "path": str(target),
            "entries": [],
            "error": "路径不在所选磁盘内",
            "status": "INVALID_PATH",
        }
    payload = browse_directory(str(resolved_target), limit=limit)
    payload.update({"disk_id": disk_id, "mount_point": disk.mount_point})
    return payload


def create_disk_directory(disk_id: str, parent: str, name: str) -> dict[str, Any]:
    """在磁盘内创建目录（先做越界与路径段校验）。"""
    disk = disk_from_id(disk_id)
    if disk is None:
        return {
            "disk_id": disk_id,
            "ok": False,
            "created": False,
            "status": STATUS_UNAVAILABLE,
            "detail": "磁盘未挂载或已断开",
        }
    clean_name = name.strip()
    if not clean_name or clean_name in {".", ".."} or "/" in clean_name or "\\" in clean_name:
        return {
            "disk_id": disk_id,
            "ok": False,
            "created": False,
            "status": "INVALID_PATH",
            "detail": "目录名不能为空、不能包含路径分隔符",
        }
    mount = Path(disk.mount_point)
    try:
        parent_path = Path(parent).expanduser().resolve(strict=False)
        resolved_mount = mount.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        return {
            "disk_id": disk_id,
            "ok": False,
            "created": False,
            "status": "INVALID_PATH",
            "detail": f"路径无法解析: {exc}",
        }
    if not _within(parent_path, resolved_mount):
        return {
            "disk_id": disk_id,
            "ok": False,
            "created": False,
            "status": "INVALID_PATH",
            "detail": "父目录不在所选磁盘内",
        }
    result = create_directory(str(parent_path / clean_name))
    result["ok"] = bool(result.get("created"))
    result["disk_id"] = disk_id
    return result


# --------------------------------------------------------------------------- #
# macOS
# --------------------------------------------------------------------------- #
def _macos_disks() -> list[DiskInfo]:
    candidates: list[Path] = [Path("/")]
    volumes = Path("/Volumes")
    if volumes.is_dir():
        try:
            for entry in sorted(volumes.iterdir()):
                if entry.is_dir() and not entry.is_symlink():
                    candidates.append(entry)
        except OSError:
            pass
    disks: list[DiskInfo] = []
    seen: set[str] = set()
    for mount in candidates:
        info = _macos_volume_info(mount)
        if info is None:
            continue
        disk = _disk_from_mount(
            mount,
            total=info.get("TotalSize"),
            free=info.get("FreeSpace"),
            filesystem=str(info.get("FilesystemType") or info.get("FilesystemName") or ""),
            label=str(info.get("VolumeName") or mount.name or mount),
            external=bool(info.get("Internal") is False),
            removable=bool(info.get("RemovableMedia") or info.get("EjectableMedia")),
            volume_uuid=str(info.get("VolumeUUID") or ""),
            device=str(info.get("DeviceIdentifier") or ""),
        )
        if disk is None or disk.disk_id in seen:
            continue
        seen.add(disk.disk_id)
        disks.append(disk)
    return disks


def _macos_volume_info(path: Path) -> dict[str, Any] | None:
    try:
        proc = subprocess.run(
            ["diskutil", "info", "-plist", str(path)],
            capture_output=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    try:
        payload = plistlib.loads(proc.stdout)
    except (ValueError, plistlib.InvalidFileException):
        return None
    return payload if isinstance(payload, dict) else None


# --------------------------------------------------------------------------- #
# Linux
# --------------------------------------------------------------------------- #
def _linux_disks() -> list[DiskInfo]:
    disks: list[DiskInfo] = []
    seen_mounts: set[str] = set()
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        device, mount_raw, filesystem = parts[0], parts[1], parts[2]
        if filesystem.lower() in _PSEUDO_FILESYSTEMS:
            continue
        mount = Path(mount_raw.replace("\\040", " "))
        if not mount.is_dir():
            continue
        resolved = str(mount.resolve(strict=False))
        if resolved in seen_mounts:
            continue
        seen_mounts.add(resolved)
        removable = _linux_removable(device)
        disk = _disk_from_mount(
            mount,
            total=None,
            free=None,
            filesystem=filesystem,
            label=mount.name or resolved,
            external=removable or resolved.startswith(("/media/", "/run/media/", "/mnt/")),
            removable=removable,
            volume_uuid="",
            device=device,
        )
        if disk is not None:
            disks.append(disk)
    return disks


def _linux_removable(device: str) -> bool:
    name = Path(device).name
    if not name:
        return False
    candidates = [Path("/sys/block") / name / "removable"]
    # /dev/sdb1 → /sys/block/sdb/removable
    if name[-1:].isdigit():
        candidates.append(Path("/sys/block") / name.rstrip("0123456789") / "removable")
    for candidate in candidates:
        try:
            return candidate.read_text(encoding="utf-8").strip() == "1"
        except OSError:
            continue
    return False


# --------------------------------------------------------------------------- #
# Windows
# --------------------------------------------------------------------------- #
def _windows_kernel32() -> Any:  # pragma: no cover - 仅 Windows
    import ctypes

    windll = ctypes.__dict__.get("windll")
    if windll is None:  # pragma: no cover - 非 Windows 解释器不会走到这里
        raise RuntimeError("Windows API unavailable")
    return windll.kernel32


def _windows_disks() -> list[DiskInfo]:  # pragma: no cover - 仅 Windows
    import ctypes

    kernel32 = _windows_kernel32()
    drives = kernel32.GetLogicalDrives()
    disks: list[DiskInfo] = []
    for index in range(26):
        if not (drives & (1 << index)):
            continue
        letter = f"{chr(ord('A') + index)}:\\"
        drive_type = kernel32.GetDriveTypeW(ctypes.c_wchar_p(letter))
        if drive_type not in (2, 3, 4, 5, 6):  # removable/fixed/remote/cdrom/ramdisk
            continue
        total, free = _windows_free_space(letter)
        label = _windows_volume_label(letter)
        filesystem = _windows_filesystem(letter)
        removable = drive_type == 2
        kind = (
            _KIND_NETWORK
            if drive_type == 4
            else _KIND_REMOVABLE
            if removable
            else _KIND_EXTERNAL
            if drive_type in (2, 5, 6)
            else _KIND_SYSTEM
            if letter.upper().startswith(os.environ.get("SYSTEMDRIVE", "C:").upper())
            else _KIND_EXTERNAL
        )
        disk = _disk_from_mount(
            Path(letter),
            total=total,
            free=free,
            filesystem=filesystem,
            label=label or letter,
            external=kind in {_KIND_EXTERNAL, _KIND_REMOVABLE},
            removable=removable,
            volume_uuid="",
            device=letter,
            kind_override=kind,
        )
        if disk is not None:
            disks.append(disk)
    return disks


def _windows_free_space(path: str) -> tuple[int | None, int | None]:  # pragma: no cover
    import ctypes

    kernel32 = _windows_kernel32()
    free = ctypes.c_ulonglong(0)
    total = ctypes.c_ulonglong(0)
    ok = kernel32.GetDiskFreeSpaceExW(
        ctypes.c_wchar_p(path),
        ctypes.byref(free),
        ctypes.byref(total),
        None,
    )
    if not ok:
        return None, None
    return int(total.value), int(free.value)


def _windows_volume_label(path: str) -> str:  # pragma: no cover
    import ctypes

    kernel32 = _windows_kernel32()
    buffer = ctypes.create_unicode_buffer(261)
    ok = kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(path), buffer, 261, None, None, None, None, 0
    )
    return buffer.value if ok else ""


def _windows_filesystem(path: str) -> str:  # pragma: no cover
    import ctypes

    kernel32 = _windows_kernel32()
    buffer = ctypes.create_unicode_buffer(261)
    ok = kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(path), None, 0, None, None, None, buffer, 261
    )
    return buffer.value if ok else ""


# --------------------------------------------------------------------------- #
# 共用
# --------------------------------------------------------------------------- #
def _disk_from_mount(
    mount: Path,
    *,
    total: int | None,
    free: int | None,
    filesystem: str,
    label: str,
    external: bool,
    removable: bool,
    volume_uuid: str,
    device: str,
    kind_override: str | None = None,
) -> DiskInfo | None:
    stats = _statvfs(mount)
    if stats is not None:
        fs_total, fs_free, readonly = stats
        # 挂载文件系统是容量的事实来源；diskutil 的 APFS 容器容量可能包含
        # 其他卷，甚至给出 FreeSpace=0（本机实测）。
        if fs_total > 0:
            total = fs_total
        if fs_free >= 0:
            free = fs_free
    else:
        readonly = False
    if total is None and free is None and not mount.exists():
        return None
    if total is not None and free is not None and free > total:
        free = total
    used = None if total is None or free is None else max(0, total - free)
    writable = mount.is_dir() and os.access(mount, os.W_OK) and not readonly
    is_system = str(mount.resolve(strict=False)) == "/"
    if kind_override is not None:
        kind = kind_override
    elif is_system:
        kind = _KIND_SYSTEM
    elif filesystem.lower() in _NETWORK_FILESYSTEMS:
        kind = _KIND_NETWORK
    elif removable:
        kind = _KIND_REMOVABLE
    elif external:
        kind = _KIND_EXTERNAL
    else:
        kind = _KIND_UNKNOWN
    if readonly:
        status = STATUS_READ_ONLY
    elif not mount.exists():
        status = STATUS_UNAVAILABLE
    elif not writable:
        status = STATUS_PERMISSION_DENIED
    else:
        status = STATUS_ONLINE
    disk_id = _disk_id(volume_uuid, device, mount)
    suggested = str(Path.home() / "ResearchData") if is_system else str(mount / "ResearchData")
    return DiskInfo(
        disk_id=disk_id,
        name=label or mount.name or str(mount),
        label=label,
        mount_point=str(mount),
        total_bytes=total,
        used_bytes=used,
        free_bytes=free,
        filesystem=filesystem,
        kind=kind,
        writable=writable,
        status=status,
        is_system=is_system,
        external=external,
        removable=removable,
        suggested_path=suggested,
    )


class _StatVfsStats(Protocol):
    f_blocks: int
    f_frsize: int
    f_bavail: int


def _statvfs(mount: Path) -> tuple[int, int, bool] | None:
    """返回 ``(total, free, readonly)``；Windows 没有 ``os.statvfs`` 时走回退。"""
    statvfs = getattr(os, "statvfs", None)
    if statvfs is None:
        return _disk_usage_fallback(mount)
    try:
        stats = cast(_StatVfsStats, statvfs(mount))
    except (OSError, ValueError):
        return None
    total = stats.f_blocks * stats.f_frsize
    free = stats.f_bavail * stats.f_frsize
    readonly = bool(getattr(stats, "f_flag", 0) & getattr(os, "ST_RDONLY", 1))
    return total, free, readonly


def _disk_usage_fallback(mount: Path) -> tuple[int, int, bool] | None:
    """``shutil.disk_usage`` 跨平台回退（Windows 使用 ``GetDiskFreeSpaceExW``）。"""
    try:
        usage = shutil.disk_usage(mount)
    except (OSError, ValueError):
        return None
    return int(usage.total), int(usage.free), _is_readonly_volume(mount)


def _is_readonly_volume(mount: Path) -> bool:
    """Windows 只读卷检测（``FILE_READ_ONLY_VOLUME``）；其他平台返回 ``False``。"""
    if os.name != "nt":  # pragma: no cover - 仅 Windows
        return False
    try:  # pragma: no cover - 仅 Windows
        import ctypes

        kernel32 = _windows_kernel32()
        flags = ctypes.c_ulong(0)
        ok = kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(str(mount)), None, 0, None, None, ctypes.byref(flags), None, 0
        )
        return bool(ok and flags.value & 0x80000)  # FILE_READ_ONLY_VOLUME
    except Exception:  # pragma: no cover - 平台 API 失败按可写处理，由 os.access 兜底
        return False


def _disk_id(volume_uuid: str, device: str, mount: Path) -> str:
    if volume_uuid.strip():
        return f"disk-{volume_uuid.strip().lower()}"
    if device.strip():
        clean = device.strip().strip("/").replace("/", "-")
        return f"disk-{clean.lower()}"
    digest = hashlib.sha256(str(mount.resolve(strict=False)).encode("utf-8")).hexdigest()
    return f"disk-{digest[:12]}"


def _within(path: Path, root: Path) -> bool:
    try:
        return path == root or path.is_relative_to(root)
    except (OSError, ValueError):
        return False
