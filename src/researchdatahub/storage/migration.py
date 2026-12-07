"""安全迁移：把已校验完成的文件搬到新的存储根。

不变量
------
* **正在写入的文件不搬**：请求下仍有 QUEUED/RUNNING/VERIFYING/RETRY_WAIT 任务时直接拒绝。
* **先验证再删除**：复制后重算 sha256，与记录一致才替换并删除源文件。
* **失败可回滚**：复制失败只清理临时文件，源文件与数据库都不变。
* **幂等**：目标已存在且内容一致时记为 SKIP，不重复复制。
* 默认 ``dry_run=True``：只输出计划，不搬任何字节。
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from researchdatahub.core.errors import RdhError
from researchdatahub.core.models import FileRecord
from researchdatahub.studio.validator import default_storage_probe

__all__ = ["MigrationItem", "MigrationReport", "migrate_request"]

_ACTIVE_STATES = ("QUEUED", "RUNNING", "VERIFYING", "RETRY_WAIT", "PAUSED")


@dataclass
class MigrationItem:
    """单个文件的迁移计划或结果。"""

    file_id: str
    source_path: str
    target_path: str
    size_bytes: int
    action: str = "COPY"
    detail: str | None = None

    def as_dict(self) -> dict[str, object]:
        """JSON 视图。"""
        return {
            "file_id": self.file_id,
            "source_path": self.source_path,
            "target_path": self.target_path,
            "size_bytes": self.size_bytes,
            "action": self.action,
            "detail": self.detail,
        }


@dataclass
class MigrationReport:
    """整次迁移的汇总。``dry_run=True`` 时 ``moved`` 表示"将迁移"。"""

    request_id: str
    target_root: str
    dry_run: bool
    items: list[MigrationItem] = field(default_factory=list)
    moved: int = 0
    skipped: int = 0
    failed: int = 0
    bytes_total: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """没有任何失败项。"""
        return self.failed == 0

    def as_dict(self) -> dict[str, object]:
        """JSON 视图。"""
        return {
            "request_id": self.request_id,
            "target_root": self.target_root,
            "dry_run": self.dry_run,
            "ok": self.ok,
            "moved": self.moved,
            "skipped": self.skipped,
            "failed": self.failed,
            "bytes_total": self.bytes_total,
            "errors": list(self.errors),
            "items": [item.as_dict() for item in self.items],
        }


def _digest(path: Path, algorithm: str) -> str:
    """按记录的算法重算文件摘要。支持 sha256 / sha256-16 / md5 / crc32。"""
    if algorithm == "crc32":
        import zlib

        value = 0
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                value = zlib.crc32(chunk, value)
        return f"{value & 0xFFFFFFFF:08x}"
    if algorithm not in ("sha256", "sha256-16", "md5"):
        raise RdhError(
            f"不支持校验算法 {algorithm!r}，拒绝迁移",
            detail={"supported": ["sha256", "sha256-16", "md5", "crc32"]},
        )
    digest = hashlib.new("sha256" if algorithm.startswith("sha256") else "md5")
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    hexdigest = digest.hexdigest()
    return hexdigest[:16] if algorithm == "sha256-16" else hexdigest


def _record_checksum(record: FileRecord) -> tuple[str, str]:
    checksum = record.checksum
    return checksum.algorithm, checksum.hexdigest


def _matches(path: Path, record: FileRecord) -> bool:
    algorithm, expected = _record_checksum(record)
    try:
        return _digest(path, algorithm) == expected
    except (OSError, RdhError):
        return False


def _probe_without_creating(path: Path, required_bytes: int = 0) -> tuple[bool, str]:
    """dry-run 用：不创建任何目录，只检查最近的已存在祖先是否可写。"""
    ancestor = path
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    if not ancestor.is_dir():
        return False, "目标路径的祖先不是目录"
    if not os.access(ancestor, os.W_OK):
        return False, f"最近的已存在目录不可写：{ancestor}"
    try:
        free = shutil.disk_usage(ancestor).free
    except OSError as exc:
        return False, f"无法读取剩余空间：{exc}"
    if free - required_bytes < 0:
        return False, f"剩余空间不足：需要 {required_bytes} 字节，可用 {free} 字节"
    return True, f"演练：将创建于 {path}（所在卷可用 {free} 字节）"


def _active_tasks(ctx: Any, request_id: str) -> list[str]:
    placeholders = ",".join("?" for _ in _ACTIVE_STATES)
    with contextlib.closing(ctx.factory.connect()) as connection:
        rows = connection.execute(
            f"SELECT task_id FROM tasks WHERE request_id = ? AND state IN ({placeholders})",
            (request_id, *_ACTIVE_STATES),
        ).fetchall()
    return [str(row[0]) for row in rows]


def migrate_request(
    ctx: Any,
    *,
    request_id: str,
    target_root: str,
    dry_run: bool = True,
) -> MigrationReport:
    """迁移一个请求下的全部文件。

    Raises
    ------
    RdhError
        仍有活动任务、目标根不可用，或请求没有可迁移文件。
    """
    active = _active_tasks(ctx, request_id)
    if active:
        raise RdhError(
            "请求下仍有未完成任务，禁止迁移",
            detail={"request_id": request_id, "tasks": active[:20]},
        )

    target = Path(target_root).expanduser()
    report = MigrationReport(request_id=request_id, target_root=str(target), dry_run=dry_run)
    if dry_run:
        ok, detail = _probe_without_creating(target)
    else:
        ok, detail = default_storage_probe(str(target), 0)
    if not ok:
        raise RdhError("目标存储根不可用", detail={"root": str(target), "reason": detail})

    repository = ctx.repository()
    try:
        records = list(repository.list_file_records(request_id=request_id))
        if not records:
            raise RdhError("请求下没有已完成的文件可迁移", detail={"request_id": request_id})
        source_root = Path(ctx.storage_root)
        for record in records:
            report.items.append(_plan_item(record, source_root, target))
        total_required = sum(item.size_bytes for item in report.items)
        if dry_run:
            ok, detail = _probe_without_creating(target, total_required)
        else:
            ok, detail = default_storage_probe(str(target), total_required)
        if not ok:
            raise RdhError(
                "目标存储根空间不足",
                detail={"root": str(target), "required_bytes": total_required, "reason": detail},
            )
        for item, record in zip(report.items, records, strict=True):
            if dry_run:
                report.moved += 1
                report.bytes_total += item.size_bytes
                continue
            _execute_item(item, record, repository, report)
    finally:
        repository.close()
    return report


def _plan_item(record: FileRecord, source_root: Path, target_root: Path) -> MigrationItem:
    source = Path(record.local_path)
    try:
        relative = source.relative_to(source_root)
    except ValueError:
        relative = Path(record.dataset_id) / source.name
    return MigrationItem(
        file_id=record.file_id,
        source_path=str(source),
        target_path=str(target_root / relative),
        size_bytes=record.size_bytes,
    )


def _execute_item(
    item: MigrationItem,
    record: FileRecord,
    repository: Any,
    report: MigrationReport,
) -> None:
    source = Path(item.source_path)
    target = Path(item.target_path)
    algorithm, _expected = _record_checksum(record)
    if not source.is_file():
        item.action = "FAILED"
        item.detail = "源文件不存在"
        report.failed += 1
        report.errors.append(f"{record.file_id}: 源文件不存在")
        return

    if target.is_file():
        if target.stat().st_size == source.stat().st_size and _matches(target, record):
            item.action = "SKIP"
            item.detail = "目标已存在且校验一致"
            repository.relocate_file(record.file_id, new_path=str(target))
            report.skipped += 1
            return
        # 目标已有不同内容：这是与本次迁移无关的数据，绝不能静默覆盖。
        item.action = "FAILED"
        item.detail = "目标已存在且内容不一致（拒绝覆盖）"
        report.failed += 1
        report.errors.append(f"{record.file_id}: 目标路径已有不同内容")
        return

    if target.exists() and not target.is_file():
        item.action = "FAILED"
        item.detail = "目标路径已存在且不是普通文件"
        report.failed += 1
        report.errors.append(f"{record.file_id}: 目标路径被占用")
        return

    if not _matches(source, record):
        item.action = "FAILED"
        item.detail = f"源文件 {algorithm} 校验与记录不一致（拒绝迁移损坏文件）"
        report.failed += 1
        report.errors.append(f"{record.file_id}: 源文件校验失败")
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.rdh-migrating")
    try:
        shutil.copyfile(source, tmp)
        if not _matches(tmp, record):
            raise RdhError("复制后校验失败", detail={"file_id": record.file_id})
        if target.exists():
            raise RdhError("目标文件在迁移过程中出现，拒绝覆盖", detail={"file_id": record.file_id})
        os.replace(tmp, target)
    except (OSError, RdhError) as exc:
        tmp.unlink(missing_ok=True)
        item.action = "FAILED"
        item.detail = f"{type(exc).__name__}: {exc}"
        report.failed += 1
        report.errors.append(f"{record.file_id}: {item.detail}")
        return

    try:
        repository.relocate_file(record.file_id, new_path=str(target))
    except Exception as exc:
        target.unlink(missing_ok=True)
        item.action = "FAILED"
        item.detail = f"更新记录失败，已回滚目标文件：{exc}"
        report.failed += 1
        report.errors.append(f"{record.file_id}: {item.detail}")
        return

    try:
        source.unlink()
    except OSError as exc:  # 源文件删除失败不致命：目标已就绪、记录已更新
        item.detail = f"已迁移，但源文件删除失败：{exc}"
    item.action = "MOVED"
    report.moved += 1
    report.bytes_total += item.size_bytes
