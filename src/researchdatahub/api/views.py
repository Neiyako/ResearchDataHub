"""只读视图：把 SQLite 事实聚合成前端需要的快照。

原则
----
* **只用已有事实**：计数来自 ``tasks.state``，字节来自 ``files.size_bytes`` 与
  ``transfer_logs.bytes_transferred``，速度来自真实写入事件的时间窗口。
* **不猜 ETA**：剩余数据量未知或速度为零时返回 ``null``，前端显示"计算中/不可用"。
* 单次快照只用一个连接、一条聚合查询，避免 WS 高频推送把数据库打满。
"""

from __future__ import annotations

import contextlib
import shutil
from datetime import UTC, datetime, timedelta
from sqlite3 import Row
from typing import Any

from researchdatahub.api.context import AppContext

__all__ = [
    "dashboard_snapshot",
    "download_snapshot",
    "task_rows",
    "validation_report",
]

_STATE_ORDER = (
    "PENDING",
    "PLANNED",
    "QUEUED",
    "RUNNING",
    "VERIFYING",
    "RETRY_WAIT",
    "PAUSED",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
    "SKIPPED",
    "QUARANTINED",
)


def _speed_window(ctx: AppContext, *, seconds: int = 15, plan_id: str | None = None) -> float:
    since = (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()
    sql = (
        "SELECT COALESCE(SUM(l.bytes_transferred), 0) FROM transfer_logs AS l "
        "JOIN tasks AS t ON t.task_id = l.task_id "
        "WHERE l.event_type = 'bytes_flushed' AND l.timestamp >= ? "
        "AND t.archived_at IS NULL"
    )
    params: list[object] = [since]
    if plan_id is not None:
        sql += " AND t.plan_id = ?"
        params.append(plan_id)
    with contextlib.closing(ctx.factory.connect()) as connection:
        row = connection.execute(sql, params).fetchone()
    total = float(row[0] or 0) if row else 0.0
    return total / seconds


def download_snapshot(
    ctx: AppContext, *, plan_id: str | None = None, task_limit: int = 500
) -> dict[str, Any]:
    """下载中心快照：计数、字节、速度、ETA、任务明细。"""
    # 已"移除记录"（软删除）的任务不计入下载中心任何统计。
    where = " WHERE archived_at IS NULL"
    params: list[object] = []
    if plan_id is not None:
        where += " AND plan_id = ?"
        params.append(plan_id)
    with contextlib.closing(ctx.factory.connect()) as connection:
        rows = connection.execute(
            "SELECT state, COUNT(*) FROM tasks" + where + " GROUP BY state", params
        ).fetchall()
        counts = dict.fromkeys(_STATE_ORDER, 0)
        for state, count in rows:
            counts[str(state)] = int(count)
        total_tasks = sum(counts.values())

        file_sql = (
            "SELECT COALESCE(SUM(f.size_bytes), 0), COUNT(*) FROM files AS f "
            "JOIN tasks AS t ON t.task_id = f.task_id "
            "WHERE t.archived_at IS NULL AND f.deleted_at IS NULL"
        )
        if plan_id is not None:
            file_sql += " AND t.plan_id = ?"
        file_row = connection.execute(file_sql, params).fetchone()
        completed_bytes = int(file_row[0]) if file_row else 0
        completed_files = int(file_row[1]) if file_row else 0

        worker_sql = (
            "SELECT COUNT(DISTINCT worker_id) FROM tasks "
            "WHERE state = 'RUNNING' AND archived_at IS NULL"
        )
        worker_params: list[object] = []
        if plan_id is not None:
            worker_sql += " AND plan_id = ?"
            worker_params.append(plan_id)
        worker_row = connection.execute(worker_sql, worker_params).fetchone()
        active_workers = int(worker_row[0]) if worker_row else 0

        expected_sql = (
            "SELECT COALESCE(SUM(a.size_bytes), 0) FROM tasks AS t "
            "JOIN assets AS a ON a.asset_id = t.asset_id WHERE t.archived_at IS NULL"
        )
        if plan_id is not None:
            expected_sql += " AND t.plan_id = ?"
        expected_row = connection.execute(expected_sql, params).fetchone()
        expected_bytes = int(expected_row[0]) if expected_row else 0

    speed = _speed_window(ctx, plan_id=plan_id)
    remaining = max(0, expected_bytes - completed_bytes)
    eta_seconds = (remaining / speed) if speed > 0 and expected_bytes > 0 else None
    pending_states = {"PENDING", "PLANNED", "QUEUED", "RETRY_WAIT", "RUNNING", "VERIFYING"}
    remaining_tasks = sum(counts[state] for state in pending_states)
    return {
        "plan_id": plan_id,
        "counts": counts,
        "total_tasks": total_tasks,
        "remaining_tasks": remaining_tasks,
        "completed_tasks": counts.get("COMPLETED", 0),
        "failed_tasks": counts.get("FAILED", 0),
        "quarantined_tasks": counts.get("QUARANTINED", 0),
        "completed_files": completed_files,
        "completed_bytes": completed_bytes,
        "expected_bytes": expected_bytes,
        "throughput_bps": speed,
        "active_workers": active_workers,
        "eta_seconds": eta_seconds,
        "generated_at": datetime.now(UTC).isoformat(),
    }


def task_rows(
    ctx: AppContext, *, plan_id: str | None = None, limit: int = 500
) -> list[dict[str, Any]]:
    """任务列表（含目标路径、错误、尝试次数）。"""
    sql = (
        "SELECT t.task_id, t.plan_id, t.request_id, t.state, t.priority, t.attempt, "
        "t.max_attempts, t.started_at, t.finished_at, t.last_error, t.worker_id, "
        "a.file_name, a.size_bytes, a.source_id, a.access_route "
        "FROM tasks AS t JOIN assets AS a ON a.asset_id = t.asset_id "
        "WHERE t.archived_at IS NULL"
    )
    params: list[object] = []
    if plan_id is not None:
        sql += " AND t.plan_id = ?"
        params.append(plan_id)
    sql += " ORDER BY t.priority DESC, t.task_id ASC LIMIT ?"
    params.append(max(1, min(limit, 2000)))
    with contextlib.closing(ctx.factory.connect()) as connection:
        rows: list[Row] = connection.execute(sql, params).fetchall()
    return [_task_row_to_dict(row) for row in rows]


def _task_row_to_dict(row: Row) -> dict[str, Any]:
    return {
        "task_id": str(row[0]),
        "plan_id": str(row[1]),
        "request_id": str(row[2]),
        "state": str(row[3]),
        "priority": int(row[4]),
        "attempt": int(row[5]),
        "max_attempts": int(row[6]),
        "started_at": row[7],
        "finished_at": row[8],
        "last_error": row[9],
        "worker_id": row[10],
        "file_name": str(row[11]),
        "size_bytes": int(row[12]),
        "source_id": str(row[13]),
        "access_route": str(row[14]),
    }


def dashboard_snapshot(ctx: AppContext) -> dict[str, Any]:
    """Dashboard：任务计数 + 速度 + 存储 + 作业 + 用户级任务 + 数据源健康摘要。"""
    from researchdatahub.api.source_status import describe_source_status
    from researchdatahub.api.task_view import collect_views

    downloads = download_snapshot(ctx)
    plans = ctx.studio.list_plans(limit=5)
    jobs = ctx.studio.list_jobs(limit=10)
    views = collect_views(ctx)[:5]
    try:
        data_root = ctx.default_data_root()
        usage = shutil.disk_usage(data_root)
        storage_ok = True
    except OSError:
        data_root = ctx.default_data_root()
        usage = None
        storage_ok = False
    try:
        source_status = describe_source_status(ctx)
    except Exception:  # 数据源装配失败不应让首页整体 500
        source_status = {"sources": [], "config_ready": False, "config_error": ctx.sources_error}
    return {
        "downloads": downloads,
        "views": [item.as_dict() for item in views],
        "plans": [
            {
                "plan_id": item.plan_id,
                "title": item.title,
                "status": item.status.value,
                "version": item.current_version,
                "updated_at": item.updated_at.isoformat(),
            }
            for item in plans
        ],
        "jobs": [
            {
                "job_id": job.job_id,
                "plan_id": job.plan_id,
                "plan_version": job.plan_version,
                "state": job.state,
                "error": job.error,
                "created_at": job.created_at.isoformat(),
                "updated_at": job.updated_at.isoformat(),
            }
            for job in jobs
        ],
        "storage": {
            "root": data_root,
            "state_root": str(ctx.storage_root),
            "usable": storage_ok,
            "free_bytes": usage.free if usage is not None else None,
            "total_bytes": usage.total if usage is not None else None,
        },
        "sources": source_status.get("sources", []),
        "sources_ready": ctx.sources_config is not None,
        "sources_error": ctx.sources_error,
    }


def validation_report(ctx: AppContext, *, request_id: str) -> dict[str, Any]:
    """需求级校验汇总：文件、完整性报告、失败与缺失清单。"""
    with contextlib.closing(ctx.factory.connect()) as connection:
        file_rows = connection.execute(
            "SELECT f.file_id, f.local_path, f.size_bytes, f.checksum, f.source_id "
            "FROM files AS f JOIN tasks AS t ON t.task_id = f.task_id "
            "WHERE t.request_id = ? ORDER BY f.file_id",
            (request_id,),
        ).fetchall()
        report_rows = connection.execute(
            "SELECT r.report_id, r.task_id, r.status, r.checks, r.checked_at "
            "FROM integrity_reports AS r JOIN tasks AS t ON t.task_id = r.task_id "
            "WHERE t.request_id = ? ORDER BY r.checked_at",
            (request_id,),
        ).fetchall()
        failed_rows = connection.execute(
            "SELECT task_id, state, attempt, max_attempts, last_error FROM tasks "
            "WHERE request_id = ? AND state IN ('FAILED','QUARANTINED')",
            (request_id,),
        ).fetchall()
    files = [
        {
            "file_id": str(row[0]),
            "path": str(row[1]),
            "size_bytes": int(row[2]),
            "checksum": str(row[3]),
            "source_id": str(row[4]),
        }
        for row in file_rows
    ]
    reports = [
        {
            "report_id": str(row[0]),
            "task_id": str(row[1]),
            "status": str(row[2]),
            "checks": row[3],
            "checked_at": row[4],
        }
        for row in report_rows
    ]
    failures = [
        {
            "task_id": str(row[0]),
            "state": str(row[1]),
            "attempt": int(row[2]),
            "max_attempts": int(row[3]),
            "last_error": row[4],
        }
        for row in failed_rows
    ]
    return {
        "request_id": request_id,
        "files": files,
        "total_files": len(files),
        "total_bytes": sum(item["size_bytes"] for item in files),
        "integrity_reports": reports,
        "failures": failures,
        "complete": bool(files) and not failures,
    }
