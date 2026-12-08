"""下载视图上的动作：重新验证、重试失败文件、移除记录、清理文件。

语义边界（第三轮 §1.3 / §2.3）
------------------------------
* **移除记录**（archive）：软删除，可恢复，不碰磁盘。
* **清理文件**（cleanup）：删磁盘字节，保留记录与校验和，``deleted_at`` 标记。
* **重试失败文件**：派生新任务（终态不可离开状态机），并复用原执行计划继续跑。
* **重新验证**：只读磁盘，**追加**新报告，不覆盖历史。

所有动作都拒绝在"仍在下载"的文件上执行：清理运行中的文件会制造
"记录说完整、字节被截断"的不一致。
"""

from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Any

from researchdatahub.api.context import AppContext
from researchdatahub.api.task_view import collect_views, view_detail
from researchdatahub.core.errors import RdhError
from researchdatahub.integrity.revalidation import requeue_failed_tasks, revalidate_request
from researchdatahub.storage.local import COMMIT_JOURNAL_SUFFIX

__all__ = [
    "DownloadViewNotFoundError",
    "archive_view",
    "cleanup_files",
    "retry_failed",
    "revalidate_view",
    "reveal_view",
    "view_task_ids",
]


def _int_of(value: object) -> int:
    """把工具/JSON 里的数字收窄成 int（布尔与不可解析值按 0 处理）。"""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return 0
    return 0


def _allowed_roots(ctx: AppContext, detail: dict[str, Any]) -> list[Path]:
    """允许删除的根目录白名单：计划快照的存储根、用户数据根、应用状态根。

    只在白名单内的文件才会被 unlink——即使数据库被误写，也不会删到工作目录
    或用户主目录里的无关文件。
    """
    storage = detail.get("storage")
    candidates = []
    if isinstance(storage, dict) and storage.get("root"):
        candidates.append(str(storage["root"]))
    candidates.extend([ctx.default_data_root(), str(ctx.storage_root)])
    roots: list[Path] = []
    for raw in candidates:
        try:
            roots.append(Path(raw).expanduser().resolve(strict=False))
        except (OSError, RuntimeError):
            continue
    return roots


def _under_any_root(path: Path, roots: list[Path]) -> bool:
    try:
        resolved = path.expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return False
    return any(resolved.is_relative_to(root) for root in roots)


_ACTIVE_STATES = frozenset({"PENDING", "PLANNED", "QUEUED", "RUNNING", "VERIFYING", "RETRY_WAIT"})


class DownloadViewNotFoundError(RdhError):
    """请求的用户级下载任务不存在。"""

    default_code = "RDH_DOWNLOAD_VIEW_NOT_FOUND"


def _require_view(ctx: AppContext, view_id: str) -> dict[str, Any]:
    detail = view_detail(ctx, view_id)
    if detail is None:
        raise DownloadViewNotFoundError("download view not found", detail={"view_id": view_id})
    return detail


def view_task_ids(ctx: AppContext, view_id: str) -> list[str]:
    """该视图下的全部任务 ID（含已被替换为归档的）。"""
    detail = _require_view(ctx, view_id)
    return [str(task["task_id"]) for task in detail["tasks"]]


def revalidate_view(ctx: AppContext, view_id: str) -> dict[str, object]:
    """对视图下的已落盘文件重新跑完整性链。"""
    detail = _require_view(ctx, view_id)
    request_ids = [str(item) for item in detail["view"]["request_ids"]]
    if not request_ids:
        raise RdhError("download view has no request", detail={"view_id": view_id})
    from researchdatahub.integrity.checker import IntegrityChecker

    checker = IntegrityChecker(ctx.app_config.defaults.integrity)
    repository = ctx.repository()
    try:
        result = revalidate_request(repository, checker, request_ids=request_ids)
    finally:
        repository.close()
    return {"view_id": view_id, **result.as_dict()}


def retry_failed(ctx: AppContext, view_id: str, *, runner: Any | None = None) -> dict[str, object]:
    """为失败/隔离任务派生新任务并继续执行。"""
    detail = _require_view(ctx, view_id)
    failed = [
        str(task["task_id"])
        for task in detail["tasks"]
        if str(task["state"]) in ("FAILED", "QUARANTINED")
    ]
    if not failed:
        return {
            "view_id": view_id,
            "requeued": [],
            "started": False,
            "message": "没有失败或隔离的任务需要重试。",
        }
    repository = ctx.repository()
    try:
        created = requeue_failed_tasks(repository, task_ids=failed, reason="用户重试失败文件")
    finally:
        repository.close()
    if not created:
        return {
            "view_id": view_id,
            "requeued": [],
            "started": False,
            "message": "失败任务无法派生重试任务（状态已变化）。",
        }
    plan_id = detail["view"].get("plan_id")
    started = False
    job_id: str | None = None
    if runner is not None and isinstance(plan_id, str) and plan_id:
        handle = runner.resume(plan_id)
        started = True
        job_id = handle.job_id
    return {
        "view_id": view_id,
        "requeued": created,
        "started": started,
        "job_id": job_id,
        "message": (
            f"已重新入队 {len(created)} 个文件"
            + ("，并开始下载。" if started else "；请在下载中心确认执行状态。")
        ),
    }


def archive_view(ctx: AppContext, view_id: str, *, archived: bool) -> dict[str, object]:
    """移除/恢复记录（软删除，不动磁盘）。"""
    task_ids = view_task_ids(ctx, view_id)
    if not task_ids:
        raise RdhError("download view has no tasks", detail={"view_id": view_id})
    repository = ctx.repository()
    try:
        changed = repository.set_archived(task_ids, archived=archived)
    finally:
        repository.close()
    return {
        "view_id": view_id,
        "archived": archived,
        "tasks_affected": changed,
        "message": "已从下载中心移除记录（文件保留，可恢复）。"
        if archived
        else "已恢复到下载中心。",
    }


def cleanup_files(
    ctx: AppContext, view_id: str, *, confirm: bool = False, keep_records: bool = True
) -> dict[str, object]:
    """删除该视图下已完成的本地文件。

    ``confirm=False`` 时只做**预演**，返回将删除的路径与字节数——清理是不可逆操作，
    界面必须先展示影响面再让用户确认。
    """
    detail = _require_view(ctx, view_id)
    active = {
        str(task["task_id"]) for task in detail["tasks"] if str(task["state"]) in _ACTIVE_STATES
    }
    targets: list[dict[str, object]] = []
    roots = _allowed_roots(ctx, detail)
    skipped_active = 0
    for item in detail["files"]:
        if item.get("deleted"):
            continue
        if str(item.get("task_id")) in active:
            skipped_active += 1
            continue
        path = Path(str(item["local_path"]))
        targets.append(
            {
                "file_id": str(item["file_id"]),
                "path": str(path),
                "size_bytes": _int_of(item.get("size_bytes")),
                "exists": path.is_file(),
                "safe": _under_any_root(path, roots),
            }
        )
    total_bytes = sum(
        _int_of(item.get("size_bytes")) for item in targets if item.get("exists") is True
    )
    note = f"（跳过 {skipped_active} 个仍在下载的文件）" if skipped_active else ""
    if not confirm:
        return {
            "view_id": view_id,
            "dry_run": True,
            "files": len(targets),
            "bytes": total_bytes,
            "targets": targets[:50],
            "skipped_active": skipped_active,
            "message": (
                f"将删除 {len(targets)} 个文件（{total_bytes} 字节）{note}。确认后不可恢复。"
            ),
        }
    removed: list[str] = []
    failed: list[str] = []
    for item in targets:
        if item.get("safe") is not True:
            failed.append(f"{item['path']}: 不在允许清理的存储根内，已跳过")
            continue
        path = Path(str(item["path"]))
        journal = path.with_name(path.name + COMMIT_JOURNAL_SUFFIX)
        if not path.is_file():
            # 数据文件可能已被手工删除；同目录的 COMMITTED 提交日志若不一起清掉，
            # 会让同名目标永远无法再次提交（recover_pending_commits 只会报待人工处理）。
            with contextlib.suppress(OSError):
                journal.unlink(missing_ok=True)
            removed.append(str(item["file_id"]))
            continue
        try:
            path.unlink()
            with contextlib.suppress(OSError):
                journal.unlink(missing_ok=True)
        except OSError as exc:
            failed.append(f"{path}: {exc}")
            continue
        removed.append(str(item["file_id"]))
    if removed:
        repository = ctx.repository()
        try:
            repository.mark_files_deleted(removed)
        finally:
            repository.close()

    # 删除后逐个复核：磁盘上确实不存在才算清理完成。
    still_present = [str(item["path"]) for item in targets if Path(str(item["path"])).exists()]
    archived = False
    if not failed and not still_present:
        archive_view(ctx, view_id, archived=True)
        archived = True
    return {
        "view_id": view_id,
        "dry_run": False,
        "files": len(removed),
        "bytes": total_bytes,
        "failed": failed,
        "verified": not still_present,
        "still_present": still_present[:20],
        "archived": archived,
        "keep_records": keep_records,
        "message": (
            f"已删除 {len(removed)} 个文件"
            + (f"，{len(failed)} 个删除失败" if failed else "")
            + (f"，{len(still_present)} 个仍存在" if still_present else "")
            + ("；校验通过，记录已自动移除。" if archived else "；记录保留，可重试清理。")
        ),
    }


_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\s]+')
_NAME_SEPARATORS = re.compile(r"[（），,、–—：]+")


def _safe_stem(text: str) -> str:
    cleaned = _NAME_SEPARATORS.sub("_", text)
    cleaned = _UNSAFE_NAME.sub("_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned.strip("._-") or "download"


def rename_files(ctx: AppContext, view_id: str, *, confirm: bool = False) -> dict[str, object]:
    """按任务标题重命名已完成文件；``confirm=False`` 只预演。"""
    detail = _require_view(ctx, view_id)
    active = [
        str(task["task_id"]) for task in detail["tasks"] if str(task["state"]) in _ACTIVE_STATES
    ]
    if active:
        raise RdhError(
            "cannot rename files while the task is still downloading",
            detail={"view_id": view_id, "active_tasks": active[:10]},
        )
    view = detail.get("view") or {}
    title = str(view.get("title") or "").strip()
    if not title:
        raise RdhError("download view has no title", detail={"view_id": view_id})
    stem = _safe_stem(title)[:150]
    roots = _allowed_roots(ctx, detail)

    targets: list[dict[str, object]] = []
    used: set[str] = set()
    index = 0
    for item in detail["files"]:
        if item.get("deleted"):
            continue
        path = Path(str(item["local_path"]))
        if not path.is_file() or not _under_any_root(path, roots):
            continue
        index += 1
        ext = "".join(path.suffixes) or ""
        candidate = f"{stem}{ext}" if index == 1 else f"{stem}_{index}{ext}"
        serial = 2
        while candidate in used:
            candidate = f"{stem}_{index}_{serial}{ext}"
            serial += 1
        used.add(candidate)
        new_path = path.with_name(candidate)
        if new_path.exists() and new_path != path:
            # 另一个任务可能生成了同名文件；用文件标识尾部做区分，绝不覆盖。
            candidate = f"{stem}_{str(item['file_id'])[-6:]}{ext}"
            new_path = path.with_name(candidate)
        targets.append(
            {
                "file_id": str(item["file_id"]),
                "old_path": str(path),
                "new_path": str(new_path),
                "conflict": new_path.exists() and new_path != path,
            }
        )
    if not confirm:
        return {
            "view_id": view_id,
            "dry_run": True,
            "files": len(targets),
            "targets": targets[:50],
            "message": (
                f"将重命名 {len(targets)} 个文件，例如："
                f"{targets[0]['new_path'] if targets else '-'}"
            ),
        }
    renamed: list[str] = []
    failed: list[str] = []
    repository = ctx.repository()
    try:
        for item in targets:
            old = Path(str(item["old_path"]))
            new = Path(str(item["new_path"]))
            if old == new:
                continue
            if new.exists():
                failed.append(f"{new}: 目标已存在，已跳过")
                continue
            try:
                old.rename(new)
                sidecar = old.with_name(old.name + ".commit.json")
                if sidecar.is_file():
                    sidecar.rename(new.with_name(new.name + ".commit.json"))
                repository.relocate_file(str(item["file_id"]), new_path=str(new))
            except OSError as exc:
                failed.append(f"{new}: {exc}")
                continue
            renamed.append(str(new))
    finally:
        repository.close()
    return {
        "view_id": view_id,
        "dry_run": False,
        "files": len(renamed),
        "renamed": renamed[:50],
        "failed": failed,
        "message": (
            f"已重命名 {len(renamed)} 个文件" + (f"，{len(failed)} 个失败" if failed else "") + "。"
        ),
    }


def reveal_view(ctx: AppContext, view_id: str) -> dict[str, object]:
    """在系统文件管理器中显示该任务的存储目录。

    路径只取自**计划快照的存储根**（或用户数据根），且必须落在允许的根内；
    不接受任意路径，也不执行任何文件。
    """
    from researchdatahub.storage.reveal import reveal_in_file_manager

    detail = _require_view(ctx, view_id)
    roots = _allowed_roots(ctx, detail)
    # 优先定位到该任务实际文件所在目录：测试下载等视图没有存储根快照，
    # 若退回默认数据根会打开一个空目录。
    target: Path | None = None
    for item in detail.get("files") or []:
        candidate = Path(str(item.get("local_path") or ""))
        if candidate.is_file() and _under_any_root(candidate, roots):
            target = candidate.parent
            break
    if target is None:
        storage = _as_root(detail)
        target = Path(storage).expanduser() if storage else roots[0]
    if not _under_any_root(target, roots):
        raise RdhError("storage root is outside the allowed roots", detail={"path": str(target)})
    result = reveal_in_file_manager(target)
    return {"view_id": view_id, "path": str(target), **result}


def _as_root(detail: dict[str, Any]) -> str | None:
    storage = detail.get("storage")
    if isinstance(storage, dict) and isinstance(storage.get("root"), str):
        return str(storage["root"])
    view = detail.get("view")
    if isinstance(view, dict) and isinstance(view.get("storage_root"), str):
        return str(view["storage_root"])
    return None


def all_views(ctx: AppContext, *, include_archived: bool = False) -> list[dict[str, Any]]:
    """便捷包装：视图列表的 JSON 形式。"""
    return [item.as_dict() for item in collect_views(ctx, include_archived=include_archived)]
